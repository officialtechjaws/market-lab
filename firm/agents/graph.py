"""One trading cycle as a LangGraph state graph.

    market ──(bar closed)──> strategies -> research -> risk -> execute -> monitor -> END
       ├──(live, no bar closed yet: prices only)──> monitor -> END
       └──(feed over)──> END

Agents only pass data along the edges: proposals flow from the proposers to the risk node, approved proposal ids flow
to the execute node. Only the execute and monitor nodes reach the broker, and only through the execution agent."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from firm.core.models import TradeProposal

if TYPE_CHECKING:
    from .firm import Firm


class CycleState(TypedDict, total=False):
    done: bool
    idle: bool
    ts: str
    proposals: list[TradeProposal]
    approved: list[int]
    notes: list[str]


def build_graph(firm: Firm):
    g = StateGraph(CycleState)

    def market(_: CycleState) -> dict[str, Any]:
        return firm.node_market()

    def strategies(st: CycleState) -> dict[str, Any]:
        return {"proposals": [*st.get("proposals", []), *firm.node_strategies()]}

    def research(st: CycleState) -> dict[str, Any]:
        return {"proposals": [*st.get("proposals", []), *firm.node_research()]}

    def risk(st: CycleState) -> dict[str, Any]:
        return {"approved": firm.node_risk(st.get("proposals", []))}

    def execute(st: CycleState) -> dict[str, Any]:
        firm.node_execute(st.get("approved", []))
        return {}

    def monitor(_: CycleState) -> dict[str, Any]:
        firm.node_monitor()
        return {}

    for name, fn in (("market", market), ("strategies", strategies), ("research", research), ("risk", risk),
                     ("execute", execute), ("monitor", monitor)):
        g.add_node(name, fn)
    g.add_edge(START, "market")
    g.add_conditional_edges("market", lambda st: END if st.get("done") else "monitor" if st.get("idle") else "strategies",
                            {END: END, "strategies": "strategies", "monitor": "monitor"})
    g.add_edge("strategies", "research")
    g.add_edge("research", "risk")
    g.add_edge("risk", "execute")
    g.add_edge("execute", "monitor")
    g.add_edge("monitor", END)
    return g.compile()
