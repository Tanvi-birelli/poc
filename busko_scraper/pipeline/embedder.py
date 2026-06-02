"""
Embedding Generator
-------------------
Generates vector embeddings for car listings — runs independently of scraping.

Scraping populates the canonical structured fields. This step reads those
fields, builds `embedding_text` via `normalizer.build_embedding_text` at embed
time (so the template can be swapped freely), and persists the resulting
768-dim vector plus the text that produced it.

Run this AFTER scraping has populated the DB:
  python -m pipeline.embedder --batch-size 64
  python -m pipeline.embedder --model paraphrase-multilingual-mpnet-base-v2
  python -m pipeline.embedder --reembed           # recompute for all rows

Default model/dims — POC 3 must match these to get meaningful similarity:
  Model: paraphrase-multilingual-mpnet-base-v2
  Dimensions: 768
"""

import logging
import argparse
from sentence_transformers import SentenceTransformer
from pipeline.storage import Storage
from pipeline.normalizer import build_embedding_text

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "paraphrase-multilingual-mpnet-base-v2"
DEFAULT_DIMENSIONS = 768


class EmbeddingGenerator:

    def __init__(self, batch_size: int = 64, model_name: str = DEFAULT_MODEL):
        self.batch_size = batch_size
        self.model_name = model_name
        self.storage = Storage()
        logger.info(f"Loading model: {model_name}")
        self.model = SentenceTransformer(model_name)
        logger.info("Model loaded successfully")

    def run(self, reembed: bool = False):
        """
        Embed every listing that needs one.

        reembed=False (default): only rows where embedding IS NULL.
        reembed=True: clear existing embeddings first, then re-embed all.
        """
        if reembed:
            with self.storage.conn.cursor() as cur:
                cur.execute(
                    "UPDATE car_listings SET embedding = NULL, embedding_text = NULL"
                )
                self.storage.conn.commit()
            logger.info("Cleared existing embeddings — re-embedding all rows")

        total_processed = 0

        while True:
            batch = self.storage.get_listings_without_embedding(limit=self.batch_size)
            if not batch:
                logger.info("No more listings to embed. Done.")
                break

            ids = [row["id"] for row in batch]
            texts = [build_embedding_text(row) for row in batch]

            logger.info(f"Embedding batch of {len(texts)} listings...")
            embeddings = self.model.encode(
                texts,
                batch_size=self.batch_size,
                show_progress_bar=True,
                normalize_embeddings=True,
            )

            # Persist the text that was embedded too (useful for debugging
            # why a particular listing matched — and for re-embedding audits).
            for listing_id, text, embedding in zip(ids, texts, embeddings):
                self.storage.update_embedding(
                    listing_id=listing_id,
                    embedding=embedding.tolist(),
                    embedding_text=text,
                )

            total_processed += len(ids)
            logger.info(f"Total embedded so far: {total_processed}")

        logger.info(f"Embedding generation complete. Total: {total_processed}")

    def embed_single(self, text: str) -> list[float]:
        """
        Embed a single text string.
        Used by POC 3 to embed buyer query before searching.
        """
        embedding = self.model.encode(
            [text],
            normalize_embeddings=True
        )
        return embedding[0].tolist()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Generate embeddings for car listings")
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--reembed", action="store_true",
                        help="Clear all existing embeddings and re-embed from scratch")
    args = parser.parse_args()

    generator = EmbeddingGenerator(batch_size=args.batch_size, model_name=args.model)
    generator.run(reembed=args.reembed)
