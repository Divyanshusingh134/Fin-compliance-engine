import os
import logging
from dotenv import load_dotenv
import asyncpg
from pgvector.asyncpg import register_vector

load_dotenv()

logger = logging.getLogger(__name__)

async def setup_connection(conn):
    await register_vector(conn)

async def get_db_pool():
    pool = await asyncpg.create_pool(
        host="localhost",
        port=5432,
        user=os.getenv("POSTGRES_USER"),
        password=os.getenv("POSTGRES_PASSWORD"),
        database=os.getenv("POSTGRES_DB"),
        min_size=2,
        max_size=10,
        init=setup_connection
    )
    return pool

async def claim_filing(pool, filing_data: dict)-> str | None:
    INSERT_FILING_QUERY = """INSERT INTO filings(
    cik, company_name, ticker, form_type, filing_date, fiscal_year, accession_no, source_url) 
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
    ON CONFLICT (accession_no) DO NOTHING 
    RETURNING filing_id"""

    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                SELECT filing_id, status
                FROM filings 
                WHERE accession_no = $1
                FOR UPDATE
                """,
                filing_data["accession_no"]
                )
            if row is None:
                logger.info("INSERTING DATA IN FILINGS...")
                return await conn.fetchval(
                    INSERT_FILING_QUERY,
                    filing_data["cik"],
                    filing_data["company_name"],
                    filing_data["ticker"],
                    filing_data["form_type"],
                    filing_data["filing_date"],
                    filing_data["fiscal_year"],
                    filing_data["accession_no"],
                    filing_data["source_url"]
                )

            if row["status"] == "complete":
                return None
            else:
                filing_id = row["filing_id"]
                await conn.execute("DELETE FROM sections WHERE filing_id = $1", filing_id)
                await conn.execute("DELETE FROM agreements WHERE filing_id = $1", filing_id)
                await conn.execute("UPDATE filings SET status ='pending', error_message = NULL, updated_at = NOW() WHERE filing_id = $1", filing_id)
                return filing_id

async def update_filing_status(pool, filing_id, status: str, error_message: str | None = None)->None:
    async with pool.acquire() as conn:
        await conn.execute("UPDATE filings SET status = $1, error_message = $2, updated_at = NOW() WHERE filing_id = $3", status, error_message, filing_id)
        
async def insert_section(pool, section_data: dict) -> str | None:
    INSERT_SECTIONS_DATA = """INSERT INTO sections(
    filing_id, part_no, item_no, item_title, word_count)
    VALUES ($1, $2, $3, $4, $5)
    ON CONFLICT (filing_id, part_no, item_no) DO NOTHING 
    RETURNING section_id"""

    async with pool.acquire() as conn:
        logger.info("INSERTING DATA IN SECTIONS...")
        return await conn.fetchval(
            INSERT_SECTIONS_DATA,
            section_data['filing_id'],
            section_data['part_no'],
            section_data['item_no'],
            section_data['item_title'],
            section_data['word_count']
        )


async def insert_chunks(pool, chunks_data: list[tuple]) -> None:
    INSERT_CHUNKS = """INSERT INTO chunks(
    filing_id, section_id, heading_path, chunk_index, raw_text, embedding, structured_data)
    VALUES($1, $2, $3, $4, $5, $6, $7::jsonb) 
    ON CONFLICT (section_id, chunk_index) DO NOTHING 
    """

    async with pool.acquire() as conn:
        logger.info("INSERTING DATA IN CHUNKS...")
        return await conn.executemany(INSERT_CHUNKS, chunks_data)


async def insert_agreements(pool, agreements_data: dict) -> str | None:
    INSERT_AGREEMENTS = """INSERT INTO agreements(
    filing_id, agreement_name, source_url, exhibit_reference)
    VALUES($1, $2, $3, $4)
    ON CONFLICT(filing_id, exhibit_reference) DO NOTHING
    RETURNING agreement_id"""

    async with pool.acquire() as conn:
        logger.info("INSERTING DATA IN AGREEMENTS...")
        return await conn.fetchval(
            INSERT_AGREEMENTS,
            agreements_data['filing_id'],
            agreements_data['agreement_name'],
            agreements_data['source_url'],
            agreements_data['exhibit_reference']
        )

async def insert_agreement_chunks(pool, agreement_chunks_data: list[tuple]):
    INSERT_AGREEMENT_CHUNKS = """INSERT INTO agreement_chunks(
    filing_id, agreement_id, heading_path, chunk_index, raw_text, embedding, structured_data)
    VALUES($1, $2, $3, $4, $5, $6, $7::jsonb)
    ON CONFLICT (agreement_id, chunk_index) DO NOTHING
    """

    async with pool.acquire() as conn:
        logger.info("INSERT INTO AGREEMENT CHUNKS...")
        return await conn.executemany(INSERT_AGREEMENT_CHUNKS, agreement_chunks_data)
