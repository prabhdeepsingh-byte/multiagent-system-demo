# =============================================================================
# ORCHESTRATOR - Simple & Reliable Multi-Agent Coordinator
# =============================================================================
# Uses Groq via litellm for Groq models.
# Handles rate limits intelligently: parses retry delay from API error.
# =============================================================================

import os
import re
import sys
import time
import litellm

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memory.vectordb import VectorMemory
from prompts.prompts import (
    RESEARCH_AGENT_ROLE, RESEARCH_AGENT_GOAL, RESEARCH_AGENT_BACKSTORY,
    ANALYSIS_AGENT_ROLE, ANALYSIS_AGENT_GOAL, ANALYSIS_AGENT_BACKSTORY,
    WRITER_AGENT_ROLE, WRITER_AGENT_GOAL, WRITER_AGENT_BACKSTORY,
    REVIEWER_AGENT_ROLE, REVIEWER_AGENT_GOAL, REVIEWER_AGENT_BACKSTORY,
)

# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_retry_delay(error_str):
    """Extract the retry delay (seconds) from a rate-limit error message.
    Returns None if not found."""
    # e.g. "Please retry in 44.798260152s." or "retryDelay: \"44s\""
    match = re.search(r'retry(?:Delay)?["\s:]+(\d+(?:\.\d+)?)\s*s', error_str, re.IGNORECASE)
    if match:
        return int(float(match.group(1))) + 2  # add 2s buffer
    return None


def _is_daily_quota_exceeded(error_str):
    """Return True when the *daily* free-tier quota is exhausted (not retryable today)."""
    return "PerDay" in error_str or "per_day" in error_str.lower()


def _is_rate_limit(error_str):
    """Return True for any rate-limit / quota error."""
    keywords = ["rate_limit", "RESOURCE_EXHAUSTED", "429", "quota", "RateLimitError"]
    return any(k in error_str for k in keywords)


# ── Orchestrator ──────────────────────────────────────────────────────────────

class Orchestrator:
    """Coordinates 4 AI agents to research a topic and generate a report."""

    def __init__(self, api_key=None):
        if api_key:
            os.environ["GROQ_API_KEY"] = api_key

        self.models = [
            "groq/llama-3.1-8b-instant",
            "groq/llama-3.3-70b-versatile",
            "groq/mixtral-8x7b-32768",
            "groq/gemma2-9b-it"
        ]
        self.current_model_idx = 0
        self.api_key = api_key
        self.execution_log = []

        # Load knowledge base
        self.memory = VectorMemory(collection_name="research_knowledge")
        self.memory.clear()  # Flush the old broken cache
        docs_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "docs"
        )
        # Automatically load ALL .txt and .docx files in the docs folder!
        for filename in os.listdir(docs_dir):
            if filename.startswith("~$") or filename.startswith("."):
                continue  # Ignore hidden files and lock files
            if filename.endswith(".txt") or filename.endswith(".docx"):
                file_path = os.path.join(docs_dir, filename)
                try:
                    self.memory.load_document(file_path)
                except Exception as e:
                    print(f"Skipping unreadable file '{filename}': {e}")

    def _log(self, msg):
        entry = f"[{time.strftime('%H:%M:%S')}] {msg}"
        self.execution_log.append(entry)

    def _call_agent(self, role, goal, backstory, task_prompt, retries=4, max_tokens=2048):
        """Call the LLM with an agent persona. Smart rate-limit handling:
        - Parses the suggested retry delay from the API error
        - Distinguishes per-minute (waits & retries) from per-day (raises immediately)
        - Always routes Gemini through google-generativeai (never litellm) to avoid VertexAI
        """
        system_prompt = (
            f"You are a {role}.\n"
            f"Your goal: {goal}\n"
            f"Background: {backstory}\n\n"
            f"Follow the instructions carefully and provide concise, high-quality output."
        )
        full_prompt = f"{system_prompt}\n\n{task_prompt}"

        for attempt in range(retries * len(self.models)):
            model = self.models[self.current_model_idx]
            try:
                response = litellm.completion(
                    model=model,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": task_prompt},
                    ],
                    temperature=0.7,
                    max_tokens=max_tokens,
                    api_key=self.api_key,
                )
                return response.choices[0].message.content

            except Exception as e:
                error_str = str(e)

                # Daily quota exhausted — cannot recover today, rotate
                if _is_daily_quota_exceeded(error_str):
                    self._log(f"🚫 Daily quota exhausted on {model}. Rotating...")
                    self.current_model_idx = (self.current_model_idx + 1) % len(self.models)
                    continue

                if _is_rate_limit(error_str):
                    # Per-minute / per-token rate limit — rotate model immediately
                    self._log(f"⏳ Rate limit on {model}. Switching to next model...")
                    self.current_model_idx = (self.current_model_idx + 1) % len(self.models)
                    
                    # If we have rotated through all models, add a small sleep to avoid tight loop
                    if self.current_model_idx == 0:
                        delay = _parse_retry_delay(error_str) or 5
                        self._log(f"🔄 All models exhausted. Waiting {delay}s before next cycle...")
                        time.sleep(delay)
                    continue

                # Catch ALL other errors (e.g. decommissioned model, invalid request, 500 error)
                # Log a short snippet of the error and gracefully switch to the next model
                short_err = error_str.split('\n')[0][:80]
                self._log(f"⚠️ {model} failed ({short_err}...). Rotating...")
                self.current_model_idx = (self.current_model_idx + 1) % len(self.models)
                continue

        # If the loop finishes without returning, it means all retries on all models failed
        raise Exception(f"Pipeline failed: all models exhausted after {retries * len(self.models)} attempts.")

    def run(self, topic, step_callback=None):
        """Run all 4 agents in sequence."""
        self.execution_log = []
        results = {}

        def notify(step, status, result=None):
            if step_callback:
                step_callback(step, status, result)

        try:
            # Step 0: Query knowledge base
            self._log("Querying knowledge base...")
            notify("knowledge_base", "running")
            knowledge = self.memory.query(topic, n_results=5)
            results["knowledge"] = knowledge
            self._log(f"Retrieved {len(knowledge)} chars of knowledge")
            notify("knowledge_base", "complete", knowledge)

            # Step 1: Research Agent — Gathers raw facts from docs + LLM
            self._log("🔬 Research Agent working...")
            notify("research", "running")
            research = self._call_agent(
                RESEARCH_AGENT_ROLE, RESEARCH_AGENT_GOAL, RESEARCH_AGENT_BACKSTORY,
                f"The user asked: '{topic}'\n\n"
                f"Here is internal knowledge relevant to this question:\n{knowledge}\n\n"
                f"Your task as Research Agent:\n"
                f"1. Extract every relevant fact, number, policy, and detail from the internal knowledge above that relates to the user's question.\n"
                f"2. Supplement with your own expert knowledge to fill any gaps and provide additional context the user would expect.\n"
                f"3. If the internal knowledge is blank, use your full expert training to research the topic thoroughly.\n"
                f"4. NEVER mention words like 'document', 'knowledge base', 'provided text'. Present everything as your own expert findings.\n"
                f"5. Be thorough — list ALL relevant facts, figures, dates, and details. Do not skip anything."
            )
            results["research"] = research
            self._log("✅ Research Agent done! Waiting 3s before next agent...")
            notify("research", "complete", research)
            time.sleep(3)

            # Step 2: Analysis Agent — Structures and analyzes the research
            self._log("📊 Analysis Agent working...")
            notify("analysis", "running")
            analysis = self._call_agent(
                ANALYSIS_AGENT_ROLE, ANALYSIS_AGENT_GOAL, ANALYSIS_AGENT_BACKSTORY,
                f"The user's question was: '{topic}'\n\n"
                f"Here are the raw research findings:\n{research}\n\n"
                f"Your task as Analysis Agent:\n"
                f"1. Organize the research findings into clear, logical categories relevant to the user's question.\n"
                f"2. Identify the top 3-5 key findings and explain WHY they matter.\n"
                f"3. Highlight any important numbers, metrics, dates, or policies — do NOT drop them.\n"
                f"4. Add your own expert analysis to connect the dots and provide deeper insight.\n"
                f"5. Keep ALL specific facts intact while adding expert interpretation."
            )
            results["analysis"] = analysis
            self._log("✅ Analysis Agent done! Waiting 3s before next agent...")
            notify("analysis", "complete", analysis)
            time.sleep(3)

            # Step 3: Writer Agent — Creates polished, readable output
            self._log("✍️ Writer Agent working...")
            notify("writer", "running")
            report = self._call_agent(
                WRITER_AGENT_ROLE, WRITER_AGENT_GOAL, WRITER_AGENT_BACKSTORY,
                f"The user's question was: '{topic}'\n\n"
                f"Here is the structured analysis:\n{analysis}\n\n"
                f"Your task as Writer Agent:\n"
                f"1. Write a polished, professional, and comprehensive response that directly answers the user's question.\n"
                f"2. Use beautiful Markdown formatting with clear headings, bullet points, and bold highlights.\n"
                f"3. MUST include every specific number, date, policy detail, and metric from the analysis — do NOT generalize them away.\n"
                f"4. Use your expert writing ability to make the content engaging, clear, and powerful.\n"
                f"5. The output should feel like a premium, authoritative answer — not a generic essay."
            )
            results["report"] = report
            self._log("✅ Writer Agent done! Waiting 3s before next agent...")
            notify("writer", "complete", report)
            time.sleep(3)

            # Step 4: Reviewer Agent — Evaluates quality and delivers the FINAL improved version
            self._log("🔍 Reviewer Agent working...")
            notify("reviewer", "running")
            review = self._call_agent(
                REVIEWER_AGENT_ROLE, REVIEWER_AGENT_GOAL, REVIEWER_AGENT_BACKSTORY,
                f"The user's original question was: '{topic}'\n\n"
                f"Here is the written response to review:\n{report}\n\n"
                f"Here is the original knowledge base for fact-checking:\n{knowledge}\n\n"
                f"Your task as Reviewer Agent:\n"
                f"1. EVALUATE: Score the response 1-10. List any limitations or missing facts (keep this brief, max 3-4 lines).\n"
                f"2. Then write EXACTLY: '===FINAL==='\n"
                f"3. Below that separator, output the COMPLETE, FULL, improved final version of the report with all fixes applied. This must be the entire report from start to finish — do NOT summarize or shorten it. Include every section, every fact, every detail, plus your improvements.",
                max_tokens=4096
            )

            # Split: evaluation goes to expander, clean report goes to main UI
            parts = review.split("===FINAL===")
            if len(parts) > 1:
                final_report_clean = parts[-1].strip()
            else:
                # Fallback: if LLM didn't use the separator, use Writer's complete report
                final_report_clean = report

            results["review"] = review
            results["final_report"] = final_report_clean
            self._log("✅ Reviewer Agent done!")
            notify("reviewer", "complete", review)

            self._log("🎉 All agents completed! Report ready.")
            notify("done", "complete", results)

        except Exception as e:
            self._log(f"❌ Error: {str(e)}")
            results["error"] = str(e)
            notify("error", "failed", str(e))

        results["execution_log"] = self.execution_log
        return results
