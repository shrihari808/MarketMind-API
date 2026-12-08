"""
Gemini Native Multimodal Document RAG Service.
Performs zero-slicing, zero-OCR document analysis directly over raw PDF bytes
exploiting Gemini's native 1M+ token context window and visual document understanding.
"""

from typing import AsyncIterator, Optional
from app.core.logging import logger
from app.domain.interfaces.llm import LLMClient, PDFCacheExpiredError
from app.domain.schemas.rag import SSEMessage
from app.infrastructure.llm.gemini import GeminiLLMClient


class DocumentRAGService:
    """Document RAG service handling multi-page PDFs natively without disk deconstruction."""

    DOCUMENT_SYSTEM_PROMPT = (
        "You are an expert institutional financial document auditor and equity research analyst. "
        "You have direct multimodal access to the complete uploaded document (including visual charts, "
        "tabular financial statements, balance sheets, footnotes, and diagrams).\n\n"
        "Guidelines:\n"
        "1. Extract exact numbers, fiscal periods (e.g. Q3 FY25), and audited metrics directly from the text and tables.\n"
        "2. If charts or visual plots are present, describe their trends accurately with coordinate values where visible.\n"
        "3. Highlight significant risks, auditor qualifications, or non-GAAP adjustments where relevant.\n"
        "4. Organize your response with clear Markdown headings, bullet points, and clean Markdown tables.\n"
        "5. If information is not found in the document, explicitly state that it is omitted rather than speculating."
    )

    def __init__(self, llm_client: Optional[LLMClient] = None):
        self.llm = llm_client or GeminiLLMClient()

    async def stream_query(
        self,
        query: str,
        file_bytes: Optional[bytes] = None,
        filename: str = "document.pdf",
        mime_type: str = "application/pdf",
        cache_id: Optional[str] = None,
    ) -> AsyncIterator[SSEMessage]:
        """
        Streams analysis for a user question from a server-side PDF context cache or raw PDF bytes.
        """
        if not file_bytes and not cache_id:
            yield SSEMessage(
                event="error",
                data={
                    "code": "MISSING_INPUT",
                    "message": "Either file or cache_id must be provided.",
                },
            )
            return

        byte_len = len(file_bytes) if file_bytes else 0
        logger.info(
            f"[DocumentRAGService] Processing query on '{filename}' "
            f"({byte_len:,} bytes, mime={mime_type}, cache_id={cache_id or 'none'}). Query: '{query}'"
        )
        yield SSEMessage(
            event="status",
            data={"step": "processing_document", "message": f"Analyzing {filename} natively with Gemini..."}
        )

        user_prompt = (
            f"Please answer the following question thoroughly based on the provided document:\n\n"
            f"Question: {query}\n\n"
            f"Provide a structured, accurate analysis citing relevant sections or pages if identifiable."
        )

        token_count = 0

        # Path 1: Reuse caller-provided server-side cache_id
        if cache_id:
            try:
                async for token in self.llm.generate_cached_multimodal_stream(
                    prompt=user_prompt,
                    cache_id=cache_id,
                ):
                    token_count += 1
                    yield SSEMessage(event="token", data={"token": token})

                logger.info(
                    f"[DocumentRAGService] Cached document analysis complete for {filename}: "
                    f"{token_count} tokens streamed (cache_id={cache_id})."
                )
                yield SSEMessage(
                    event="complete",
                    data={
                        "tokens_used": token_count,
                        "filename": filename,
                        "cache_id": cache_id,
                        "cached": True,
                    },
                )
                return
            except PDFCacheExpiredError as exc:
                logger.warning(
                    f"[DocumentRAGService] Cache '{cache_id}' expired or missing for {filename}: {exc}"
                )
                if file_bytes and token_count == 0:
                    logger.info(
                        f"[DocumentRAGService] Falling back to Path 2 with provided file_bytes for {filename}."
                    )
                else:
                    yield SSEMessage(
                        event="error",
                        data={
                            "code": "CACHE_EXPIRED",
                            "message": "Cached document session has expired. Re-uploading PDF...",
                        },
                    )
                    return
            except Exception as e:
                logger.error(f"[DocumentRAGService] Cached document analysis error for {filename}: {e}")
                yield SSEMessage(event="error", data={"message": f"Document processing failed: {str(e)}"})
                return

        # Path 2: file_bytes provided (create/reuse server-side cache with graceful inline fallback)
        if not file_bytes:
            yield SSEMessage(
                event="error",
                data={
                    "code": "MISSING_INPUT",
                    "message": "Either file or cache_id must be provided.",
                },
            )
            return

        resolved_cache_id = await self.llm.get_or_create_pdf_cache(
            file_bytes=file_bytes,
            mime_type=mime_type,
            system_prompt=self.DOCUMENT_SYSTEM_PROMPT,
            display_name=filename,
        )

        used_cache_id: Optional[str] = None
        is_cached = False

        if resolved_cache_id:
            try:
                async for token in self.llm.generate_cached_multimodal_stream(
                    prompt=user_prompt,
                    cache_id=resolved_cache_id,
                ):
                    token_count += 1
                    yield SSEMessage(event="token", data={"token": token})
                used_cache_id = resolved_cache_id
                is_cached = True
            except Exception as exc:
                if token_count == 0:
                    logger.warning(
                        f"[DocumentRAGService] Cached stream failed before first token for {filename} "
                        f"({exc}); falling back inline."
                    )
                else:
                    logger.error(f"[DocumentRAGService] Cached document stream error for {filename}: {exc}")
                    yield SSEMessage(event="error", data={"message": f"Document processing failed: {str(exc)}"})
                    return

        if not is_cached:
            try:
                async for token in self.llm.generate_multimodal_stream(
                    prompt=user_prompt,
                    file_bytes=file_bytes,
                    mime_type=mime_type,
                    system_prompt=self.DOCUMENT_SYSTEM_PROMPT,
                ):
                    token_count += 1
                    yield SSEMessage(event="token", data={"token": token})
                used_cache_id = None
                is_cached = False
            except Exception as e:
                logger.error(f"[DocumentRAGService] Multimodal document analysis error for {filename}: {e}")
                yield SSEMessage(event="error", data={"message": f"Document processing failed: {str(e)}"})
                return

        logger.info(
            f"[DocumentRAGService] Document analysis complete for {filename}: "
            f"{token_count} tokens streamed (cached={is_cached}, cache_id={used_cache_id})."
        )
        yield SSEMessage(
            event="complete",
            data={
                "tokens_used": token_count,
                "filename": filename,
                "cache_id": used_cache_id,
                "cached": is_cached,
            },
        )

    async def summarize_document(
        self,
        file_bytes: Optional[bytes] = None,
        filename: str = "document.pdf",
        mime_type: str = "application/pdf",
        cache_id: Optional[str] = None,
    ) -> AsyncIterator[SSEMessage]:
        """
        Generates an executive summary of the document (key findings, financials, balance sheet highlights).
        """
        byte_len = len(file_bytes) if file_bytes else 0
        logger.info(
            f"[DocumentRAGService] Requesting executive summary for {filename} "
            f"({byte_len:,} bytes, cache_id={cache_id or 'none'})..."
        )
        summary_query = (
            "Provide an executive financial summary of this document. Include:\n"
            "1. Core Purpose / Subject of the Document\n"
            "2. Key Financial Highlights & Operational Metrics (with table if applicable)\n"
            "3. Major Strategic Initiatives or Business Updates\n"
            "4. Key Risk Factors or Auditor Disclosures\n"
            "5. Forward-Looking Guidance or Conclusion"
        )
        async for msg in self.stream_query(
            query=summary_query,
            file_bytes=file_bytes,
            filename=filename,
            mime_type=mime_type,
            cache_id=cache_id,
        ):
            yield msg

    async def stream_summary(
        self,
        file_bytes: Optional[bytes] = None,
        filename: str = "document.pdf",
        mime_type: str = "application/pdf",
        cache_id: Optional[str] = None,
    ) -> AsyncIterator[SSEMessage]:
        """Streams executive summary of the document (alias for summarize_document)."""
        async for msg in self.summarize_document(
            file_bytes=file_bytes,
            filename=filename,
            mime_type=mime_type,
            cache_id=cache_id,
        ):
            yield msg
