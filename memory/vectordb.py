# =============================================================================
# VECTOR DATABASE MODULE - Knowledge Storage & Retrieval
# =============================================================================
#
# This module handles storing and retrieving knowledge using ChromaDB,
# a lightweight vector database. It converts text documents into vector
# embeddings and allows semantic search to find relevant information.
#
# How it works:
#   1. Documents are loaded and split into smaller chunks
#   2. Each chunk is converted into a vector using embeddings
#   3. Vectors are stored in ChromaDB
#   4. When querying, the question is also converted to a vector
#   5. ChromaDB finds the most similar document chunks
# =============================================================================

import os
import chromadb


class VectorMemory:
    """
    A simple vector database wrapper using ChromaDB for storing
    and retrieving knowledge documents.

    ChromaDB uses a built-in embedding model (all-MiniLM-L6-v2) by default,
    so no external API is needed for embeddings.
    """

    def __init__(self, collection_name="knowledge_base", persist_dir=None):
        """
        Initialize the vector database.

        Args:
            collection_name: Name for the ChromaDB collection
            persist_dir: Directory to persist the database (optional)
        """
        # Create ChromaDB client
        # - PersistentClient saves data to disk so it survives restarts
        # - EphemeralClient (default Client) keeps data in memory only
        if persist_dir:
            self.client = chromadb.PersistentClient(path=persist_dir)
        else:
            self.client = chromadb.Client()

        # Get or create a collection (like a "table" in traditional databases)
        self.collection = self.client.get_or_create_collection(
            name=collection_name,
            metadata={"description": "Knowledge base for research agents"},
        )

        print(f"  Vector database initialized: '{collection_name}'")

    def load_document(self, file_path: str, chunk_size: int = 500):
        """
        Load a text document, split it into chunks, and store in the database.

        Args:
            file_path: Path to the text file to load
            chunk_size: Max characters per chunk (smaller = more precise retrieval)
        """
        # Check if the file exists
        if not os.path.exists(file_path):
            print(f"  File not found: {file_path}")
            return False

        # Read the document safely
        try:
            if file_path.lower().endswith(".pdf"):
                import pypdf
                text = ""
                with open(file_path, "rb") as f:
                    reader = pypdf.PdfReader(f)
                    for page in reader.pages:
                        extracted = page.extract_text()
                        if extracted:
                            text += extracted + "\n"
            elif file_path.lower().endswith(".docx") or file_path.lower().endswith(".doc"):
                import docx
                doc = docx.Document(file_path)
                text = "\n\n".join([paragraph.text for paragraph in doc.paragraphs])
            else:
                with open(file_path, "r", encoding="utf-8") as f:
                    text = f.read()
        except Exception as e:
            print(f"  Warning: Could not read {file_path}. Skipping. Error: {e}")
            return False

        # Split text into manageable chunks
        chunks = self._split_text(text, chunk_size)

        # Store each chunk in ChromaDB
        # ChromaDB automatically generates embeddings using its default model
        basename = os.path.basename(file_path).replace(" ", "_")
        ids = [f"{basename}_chunk_{i}" for i in range(len(chunks))]
        self.collection.add(
            documents=chunks,
            ids=ids,
            metadatas=[
                {"source": os.path.basename(file_path), "chunk_index": i}
                for i in range(len(chunks))
            ],
        )

        print(f"  Loaded {len(chunks)} chunks from '{os.path.basename(file_path)}'")
        return True

    def query(self, question: str, n_results: int = 5) -> str:
        """
        Search the knowledge base for information relevant to the question.

        This uses semantic search - it finds chunks that are similar in
        MEANING to your question, not just keyword matching.

        Args:
            question: The search query
            n_results: Number of relevant chunks to return

        Returns:
            A string containing the most relevant document chunks
        """
        # Don't query if the database is empty
        if self.collection.count() == 0:
            return ""

        # Query ChromaDB - it converts the question to a vector and finds
        # the most similar document chunks
        results = self.collection.query(
            query_texts=[question],
            n_results=min(n_results, self.collection.count()),
        )

        # Format the results into a readable string
        if results and results["documents"] and results["documents"][0]:
            documents = results["documents"][0]
            formatted = "\n\n---\n\n".join(documents)
            return formatted

        return ""

    def _split_text(self, text: str, chunk_size: int) -> list:
        """
        Split text into overlapping chunks for better retrieval.

        We split by paragraphs and group them into chunks that don't
        exceed the chunk_size. A small overlap between chunks ensures
        we don't lose context at chunk boundaries.

        Args:
            text: The full text to split
            chunk_size: Maximum characters per chunk

        Returns:
            List of text chunks
        """
        chunks = []
        paragraphs = text.split("\n\n")

        current_chunk = ""
        for para in paragraphs:
            para = para.strip()
            if not para:
                continue

            # If adding this paragraph exceeds the limit, save current chunk
            if len(current_chunk) + len(para) > chunk_size and current_chunk:
                chunks.append(current_chunk.strip())
                # Keep a small overlap for context continuity
                words = current_chunk.split()
                overlap = " ".join(words[-20:]) if len(words) > 20 else ""
                current_chunk = overlap + "\n\n" + para
            else:
                current_chunk += ("\n\n" + para) if current_chunk else para

        # Don't forget the last chunk
        if current_chunk.strip():
            chunks.append(current_chunk.strip())

        return chunks if chunks else [text[:chunk_size]]

    def clear(self):
        """Clear all documents from the collection."""
        self.client.delete_collection(self.collection.name)
        self.collection = self.client.get_or_create_collection(
            name=self.collection.name
        )
        print("  Knowledge base cleared.")

    def get_stats(self) -> dict:
        """Get statistics about the knowledge base."""
        return {
            "collection_name": self.collection.name,
            "document_count": self.collection.count(),
        }
