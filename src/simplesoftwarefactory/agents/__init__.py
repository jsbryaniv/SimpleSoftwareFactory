# Documentation
"""
Agents

One module per agent (Claude Code today; others later). Each exposes the same function,
run_agent(folder, prompt, session_ref, timeout_seconds, *, compact_at=None), returning an
AgentRunResult, so the launcher never needs to know which agent it is talking to. Only these
modules may mention an agent.
"""
