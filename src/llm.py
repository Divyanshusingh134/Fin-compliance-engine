import os 
import asyncio
import logging
from dotenv import load_dotenv
from google import genai
from google.genai import types, errors

load_dotenv()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

client = genai.Client()
logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


async def embed(texts: list[str], max_retries: int = 3)->list[list[float]] | None:
    if not texts:
        return []

    if any(not text.strip() for text in texts):
        logger.error("Input texts must not be empty strings")
        raise ValueError("Input texts must not be empty strings")
    
    contents = [types.Content(parts=[types.Part(text=t)]) for t in texts]
    for attempt in range(max_retries):
        try:
            response = await client.aio.models.embed_content(
                model="gemini-embedding-2",
                contents= contents,
                config=types.EmbedContentConfig(
                    output_dimensionality=768,
                    task_type="RETRIEVAL_DOCUMENT"
                )
            )
            if response.embeddings is None:
                logger.error(f"The API returned no embeddings")
                raise RuntimeError("No embeddings returned")
            
            embeddings = []
            for embedding in response.embeddings:
                if embedding.values is None:
                    logger.error(f"An embedding has no vector values")
                    raise RuntimeError("Missing embedding values")
                embeddings.append(embedding.values)
            return embeddings

        except errors.APIError as e:
            if e.code not in RETRYABLE_STATUS_CODES or attempt == max_retries - 1:
                logger.error("API Error: %s", e)
                raise
            wait_time = 2 ** (attempt + 1)
            logger.info("Transient API error (%s). Retrying in %ss...", e.code, wait_time)
            await asyncio.sleep(wait_time)


