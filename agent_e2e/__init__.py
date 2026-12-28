"""ai-agent-e2e: config-driven E2E testing for AI agents. Zero dependencies.

Everything test-related is declarative and lives OUTSIDE this package:

    config.json              (optional) global knobs: budgets, modes, tags
    scenarios/*.json         the actual tests - pure config, PR-reviewable
    agents/*.json            (optional) agent registry

This package is only the framework + runner. Test authors never edit it.

Swap points for a real project (each isolated in one module):
    agent_e2e.llm.StubLLM       -> LangChain FakeChatModel or your scripted model
    agent_e2e.llm.LiveLLM       -> your Mistral/OpenAI API call
    agent_e2e.driver.AgentDriver-> wrap your LangGraph graph (astream + checkpoints)
"""

__version__ = "1.0.0"
