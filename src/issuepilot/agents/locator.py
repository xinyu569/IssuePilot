from __future__ import annotations

from issuepilot.core.state import AgentState
from issuepilot.search.file_access import FileAccess, HostFileAccess
from issuepilot.search.hybrid_search import hybrid_search


def locator(state: AgentState, *, file_access: FileAccess | None = None) -> AgentState:
    access = file_access if file_access is not None else HostFileAccess(state.repo_path)
    results = hybrid_search(access, state.keywords, limit=12, mode=state.locator_mode)
    state.candidate_files = [result.file for result in results]
    state.context_chunks = [result.to_context_chunk() for result in results[:8]]
    state.root_cause_file = state.candidate_files[0] if state.candidate_files else None
    state.status = "located"
    return state
