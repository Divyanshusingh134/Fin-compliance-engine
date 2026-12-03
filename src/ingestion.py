import os
import json
import asyncio
import logging
from datetime import datetime
from edgar import Company, set_identity
from dotenv import load_dotenv

from db_utils import get_db_pool, claim_filing, insert_section, insert_chunks, update_filing_status, insert_agreements, insert_agreement_chunks
from parser import parse_filing, build_base_url, process_exhibits
from chunker import Chunker
from llm import embed
load_dotenv()

logger = logging.getLogger(__name__)

MY_EMAIL = os.getenv("MY_EMAIL")
MY_NAME = os.getenv("MY_NAME")

set_identity(f"{MY_NAME} {MY_EMAIL}")

SEC_10K_TITLES = {
    "1": "Business",
    "1A": "Risk Factors",
    "1B": "Unresolved Staff Comments",
    "1C": "Cybersecurity",
    "2": "Properties",
    "3": "Legal Proceedings",
    "5": "Market for Registrant's Common Equity",
    "7": "Management's Discussion and Analysis",
    "7A": "Quantitative and Qualitative Disclosures About Market Risk",
    "8": "Financial Statements and Supplementary Data",
    "9": "Changes in and Disagreements with Accountants",
    "9A": "Controls and Procedures",
}

SEC_10Q_TITLES = {
    ("I", "1"): "Financial Statements",
    ("I", "2"): "Management's Discussion and Analysis",
    ("I", "3"): "Quantitative and Qualitative Disclosures About Market Risk",
    ("I", "4"): "Controls and Procedures",
    ("II", "1"): "Legal Proceedings",
    ("II", "1A"): "Risk Factors",
    ("II", "2"): "Unregistered Sales of Equity Securities and Use of Proceeds",
    ("II", "5"): "Other Information",
    ("II", "6"): "Exhibits",
}

def get_item_title(form: str, part_no: str, item_no: str) -> str | None:
    if form == "10-K":
        return SEC_10K_TITLES.get(item_no)
    if form == "10-Q":
        return SEC_10Q_TITLES.get((part_no, item_no))
    return None

def sync_fetch_filings(ticker: str, form: str, date_range: str)->list:
    company = Company(f"{ticker}")
    return list(company.get_filings(form=form, filing_date=date_range))

def sync_parse_and_chunk_sections(html_content: str, form: str) ->dict:
    raw_sections = parse_filing(html=html_content)
    processed_data = {}

    for sec_item, blocks in raw_sections.items():
        part_no = sec_item[0] or "UNKNOWN"
        item_no = sec_item[1] or "UNKNOWN"

        item_title = get_item_title(form=form, part_no=part_no, item_no=item_no)

        chunker = Chunker(blocks=blocks)
        chunks = chunker.walk()

        processed_data[(part_no, item_no)] = {
            "part_no": part_no,
            "item_no": item_no,
            "title": item_title,
            "word_count": sum(len(c['text'].split()) for c in chunks),
            "chunks": chunks
        }

    return processed_data

def sync_parse_and_chunk_exhibit(html_content: str,  base_url: str) -> list[dict]:
    exhibits = process_exhibits(html_content=html_content, base_url=base_url)
    for ex in exhibits:
        ex["chunks"] = Chunker(blocks=ex["blocks"]).walk()

    return exhibits


class IngestionPipeline:
    def __init__(self, pool, forms=("10-K", "8-K", "10-Q"), lookback_years=5, embed_batch_size=100) -> None:
        self.pool = pool
        self.forms = forms
        self.lookback_years = lookback_years
        self.embed_batch_size = embed_batch_size

    async def ingest_ticker(self, ticker: str):
        current_year = datetime.now().year
        start_year = current_year - self.lookback_years
        date_range = f"{start_year}-01-01:{current_year}-12-31"
        for form in self.forms:
            filing_collection = await asyncio.to_thread(sync_fetch_filings, ticker=ticker, form=form, date_range=date_range)
            for filing in filing_collection:
                await self.ingest_filing(ticker=ticker, form=form, filing=filing)



    async def ingest_filing(self,  ticker: str, form: str, filing):
        fiscal_year = int(str(filing.filing_date).split('-')[0])
        actual_date_obj = datetime.strptime(str(filing.filing_date), "%Y-%m-%d").date()
        if filing.document is None:
            logger.warning(f"For {ticker} and form type: {form} Filing doesnt contain document")
            return 
        filing_data = {
            'cik': str(filing.cik).zfill(10),
            'company_name': filing.company,
            'ticker': ticker,
            'form_type': form,
            'filing_date': actual_date_obj,
            'fiscal_year': fiscal_year,
            'accession_no': filing.accession_no,
            'source_url': filing.document.url
        }
        filing_ID = await claim_filing(pool=self.pool, filing_data=filing_data)
        if filing_ID is None:
            logger.info(f"Filing {filing.accession_no} already exists. Skipping.")
            return
        html_content = await asyncio.to_thread(filing.html)
        if not html_content:
            await update_filing_status(pool=self.pool, filing_id=filing_ID, status="failed", error_message="Empty html content")
            return
        try:
            await self._ingest_sections(filing_id=filing_ID, form=form, html_content=html_content)
            await self._ingest_agreement(
                filing_id=filing_ID,
                html_content=html_content,
                base_url=build_base_url(filing),
            )
            await update_filing_status(pool=self.pool, filing_id=filing_ID, status="complete")
        except Exception as e:
            logger.exception("Failed to ingest %s", filing.accession_no)
            await update_filing_status(pool=self.pool, filing_id=filing_ID, status="failed", error_message=str(e))
            return



    async def _ingest_sections(self,  filing_id: str, form:str, html_content):
        parsed_sections = await asyncio.to_thread(sync_parse_and_chunk_sections, html_content=html_content,form=form)

        for (part_no, item_no), data in parsed_sections.items():
            section_data = {
                "filing_id": filing_id,
                "part_no": part_no,
                "item_no": f"ITEM {item_no}",
                "item_title": data.get("title"),
                "word_count": data.get("word_count")
            }
            section_ID = await insert_section(pool=self.pool, section_data=section_data)

            if section_ID is None:
                continue

            chunks_batch = await self._build_embedded_chunks(filing_id=filing_id, parent_ID=section_ID, data=data, label=f"PART {part_no} ITEM {item_no}")
            if chunks_batch:
                await insert_chunks(pool=self.pool, chunks_data=chunks_batch)

    async def _ingest_agreement(self, filing_id: str, html_content: str, base_url: str):
        exhibits = await asyncio.to_thread(sync_parse_and_chunk_exhibit, html_content=html_content, base_url=base_url)
        for ex in exhibits:
            agreement_data = {
                "filing_id": filing_id, 
                "agreement_name": ex.get("agreement_name"),
                "source_url": ex["url"],
                "exhibit_reference": ex["exhibit_reference"], 
            }
            agreement_ID = await insert_agreements(pool=self.pool, agreements_data=agreement_data)

            if agreement_ID is None:
                continue
            chunks_batch = await self._build_embedded_chunks(filing_id=filing_id, parent_ID=agreement_ID, data=ex, label=f"EX-{ex['exhibit_reference']}")
            if chunks_batch:
                await insert_agreement_chunks(pool=self.pool, agreement_chunks_data=chunks_batch)



    async def _build_embedded_chunks(self, filing_id, parent_ID, data, label) -> list[tuple]:
        raw_chunks = [c for c in data.get("chunks", []) if c.get('text', "").strip()]
        if not raw_chunks:
            return []
        text_to_embed = [c["text"] for c in raw_chunks]
        all_embeddings = []
        for i in range(0, len(text_to_embed), self.embed_batch_size):
            batch_texts = text_to_embed[i: i + self.embed_batch_size]
            batch_embed = await embed(batch_texts)
            if batch_embed is None or len(batch_texts) != len(batch_embed):
                raise RuntimeError(f"Embedding failed for {label} at batch offset {i}")
            all_embeddings.extend(batch_embed)
            
        chunks_batch = []
        for idx, (chunk_dict, emb) in enumerate(zip(raw_chunks, all_embeddings)):
            heading_path = chunk_dict.get("heading_path")

            structured_data_dict = chunk_dict.get("rows", {})
            structured_data_json = json.dumps(structured_data_dict)

            chunks_batch.append((
                filing_id,
                parent_ID,
                heading_path,
                idx,
                chunk_dict.get("text"),
                emb,
                structured_data_json
            ))
        return chunks_batch



async def main():
    pool = await get_db_pool()
    try:
        pipeline = IngestionPipeline(pool=pool)

        await pipeline.ingest_ticker("AAPL")
    finally:
        await pool.close()

if __name__ == '__main__':
    asyncio.run(main())