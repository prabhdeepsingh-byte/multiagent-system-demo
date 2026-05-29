"""
AI Research & Report Generator - Multi-Agent System Demo
Run: streamlit run ui/streamlit_app.py
Supports: Groq API & Google Gemini API
"""

import sys
import os

# --- STREAMLIT CLOUD SQLITE FIX ---
# Streamlit Cloud runs an older Linux environment with an outdated SQLite3 version.
# ChromaDB requires SQLite > 3.35.0. This hot-swaps the system sqlite3 with a modern binary.
try:
    __import__('pysqlite3')
    sys.modules['sqlite3'] = sys.modules.pop('pysqlite3')
except ImportError:
    pass # If running locally on Windows/Mac, pysqlite3 might not be installed, which is fine.

import streamlit as st
from dotenv import load_dotenv

load_dotenv()

# Setup path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from agents.orchestrator import Orchestrator

# ── Page Config ──────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Multi-Agent Demo",
    page_icon="🤖",
    layout="centered",
)

# ── Title ────────────────────────────────────────────────────────────────────
st.title("🤖 AI Research & Report Generator")
st.caption("Multi-Agent System Demo — 4 specialized AI agents work together to generate a report")
st.divider()

# ── Sidebar Config ───────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("Agent Pipeline:")
    st.markdown("1. Research Agent")
    st.markdown("2. Analysis Agent")
    st.markdown("3. Writer Agent")
    st.markdown("4. Reviewer Agent")

# ── Main Input ───────────────────────────────────────────────────────────────
st.info(
    "**Example Research Questions:**\n"
    "- What are the key points in the AGL HR Policy?\n"
    "- What is the employee vacation and leave policy?\n"
    "- Summarize the company's code of conduct and remote work guidelines.\n"
    "- Explain the benefits and performance review process."
)

topic = st.text_input(
    "Enter a research topic",
    placeholder="e.g. What are the key points in the AGL HR Policy?",
)

run = st.button("🚀 Generate Report", type="primary", use_container_width=True)

# ── Run Pipeline ─────────────────────────────────────────────────────────────
if run:
    if not os.getenv("GROQ_API_KEY"):
        st.error("❌ Please set GROQ_API_KEY in your .env file.")
        st.stop()
    if not topic:
        st.error("❌ Please enter a research topic.")
        st.stop()

    st.divider()
    st.subheader("📡 Agent Workflow")

    # Status boxes — update as each agent runs
    status_research = st.status("🔬 Research Agent",  expanded=False)
    status_analysis = st.status("📊 Analysis Agent",  expanded=False)
    status_writer   = st.status("✍️ Writer Agent",    expanded=False)
    status_reviewer = st.status("🔍 Reviewer Agent",  expanded=False)

    # Track start times for each agent
    import time as _time
    agent_start_times = {}

    def step_callback(step, status, result=None):
        """Called by orchestrator after each step to update UI IN REAL-TIME with timing."""
        status_map = {
            "research": status_research,
            "analysis": status_analysis,
            "writer":   status_writer,
            "reviewer": status_reviewer,
        }
        label_map = {
            "research": "🔬 Research Agent",
            "analysis": "📊 Analysis Agent",
            "writer":   "✍️ Writer Agent",
            "reviewer": "🔍 Reviewer Agent",
        }

        if step in status_map:
            widget = status_map[step]
            label = label_map[step]

            if status == "running":
                agent_start_times[step] = _time.time()
                widget.update(label=f"{label} — ⏳ Running...", state="running", expanded=True)
            elif status == "complete":
                elapsed = _time.time() - agent_start_times.get(step, _time.time())
                widget.update(label=f"{label} — ✅ Done ({elapsed:.1f}s)", state="complete", expanded=False)

    # Initialize the system silently
    try:
        orch = Orchestrator(api_key=os.getenv("GROQ_API_KEY"))
    except Exception as e:
        st.error(f"❌ Failed to initialize: {e}")
        st.stop()

    results = orch.run(topic, step_callback=step_callback)

    if "error" in results:
        err = results['error']
        # Daily quota gives a user-friendly message starting with 🚫
        if err.startswith("🚫 Daily"):
            st.warning(err)
        else:
            st.error(f"❌ Error: {err}")
        st.stop()

    st.divider()

    # ── Final Report ─────────────────────────────────────────────────────────
    st.subheader("📄 Final Report")
    st.markdown(results.get("final_report", "No report generated."))

    # ── Expandable intermediate outputs ──────────────────────────────────────
    st.divider()
    st.subheader("🔎 See What Each Agent Did")

    with st.expander("🔬 Research Agent Output"):
        st.markdown(results.get("research", "—"))

    with st.expander("📊 Analysis Agent Output"):
        st.markdown(results.get("analysis", "—"))

    with st.expander("✍️ Writer Agent Output"):
        st.markdown(results.get("report", "—"))

    with st.expander("🔍 Reviewer Agent Feedback"):
        st.markdown(results.get("review", "—"))

    # ── Download ─────────────────────────────────────────────────────────────
    st.divider()
    st.download_button(
        "📥 Download Report",
        data=results.get("final_report", ""),
        file_name="report.doc",
        mime="application/msword",
        use_container_width=True,
    )
