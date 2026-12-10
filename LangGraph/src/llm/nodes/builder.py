# src/llm/nodes/builder.py
"""Deterministic workflow-graph mutation helpers.

Used by the manual "build" action (see management.py's MANAGER_SYSTEM for the
{op, args} instruction format) and by auto_builder.py's automatic build step.
"""

from src.llm.state.state import WorkflowState
from src.llm.state.graph import CONFIG_KEYS, find_cycle, new_graph_node, NodePosition
from src.llm.nodes._helpers import _log


def add_node(
    graph: dict,
    process_id: str,
    server_url: str,
    inputs: dict | None = None,
    node_id: str | None = None,
    position: NodePosition | None = None,
    config: dict | None = None,
    input_names: list[str] | None = None,
    output_names: list[str] | None = None,
) -> dict:
    nodes = list(graph.get("nodes", []))
    node_id = node_id or f"{process_id}_{len(nodes)}"
    nodes = [n for n in nodes if n.get("id") != node_id]
    nodes.append(new_graph_node(
        node_id, process_id, server_url,
        inputs=inputs, position=position, config=config,
        node_index=len(nodes),
        input_names=input_names, output_names=output_names,
    ))
    return {"nodes": nodes, "edges": graph.get("edges", [])}


def add_top_candidate(graph: dict, candidates: list[dict], node_id: str | None = None) -> dict:
    """Deterministically add the #1 ranked search result as a graph node.

    Unlike `add_node`, the process is not named by the caller - it is always
    `candidates[0]`, i.e. the top-searched process from the most recent
    `search_ogc_processes` ranking. No LLM selection involved.
    """
    if not candidates:
        raise ValueError("No candidate processes to build from.")

    top = candidates[0]
    process_id = top.get("process_id")
    server_url = top.get("server_url")
    if not process_id or not server_url:
        raise ValueError("Top candidate is missing process_id or server_url.")

    return add_node(graph, process_id, server_url, node_id=node_id)


def remove_node(graph: dict, node_id: str) -> dict:
    nodes = [n for n in graph.get("nodes", []) if n.get("id") != node_id]
    edges = [
        e for e in graph.get("edges", [])
        if e.get("source") != node_id and e.get("target") != node_id
    ]
    return {"nodes": nodes, "edges": edges}



def connect(graph, source, target, source_output="default", target_input="default"):
    """Connect two nodes using declared output and input ports."""
    node_by_id = {n["id"]: n for n in graph["nodes"]}

    if source not in node_by_id:
        raise ValueError(f"Source node '{source}' not found")
    if target not in node_by_id:
        raise ValueError(f"Target node '{target}' not found")
    if source == target:
        raise ValueError("Cannot connect a node to itself")

    source_node = node_by_id[source]
    target_node = node_by_id[target]

    source_outputs = source_node.get("outputs", [])
    target_inputs = target_node.get("inputs", [])

    if source_outputs and source_output not in source_outputs:
        raise ValueError(
            f"Output '{source_output}' not found on node '{source}'. "
            f"Available outputs: {source_outputs}"
        )

    if target_inputs and target_input not in target_inputs:
        raise ValueError(
            f"Input '{target_input}' not found on node '{target}'. "
            f"Available inputs: {target_inputs}"
        )

    new_edge = {
        "source": source,
        "source_output": source_output,
        "target": target,
        "target_input": target_input,
    }

    # Replace an existing edge connected to the same target input.
    graph["edges"] = [
        edge for edge in graph["edges"]
        if not (
            edge["target"] == target
            and edge.get("target_input", "default") == target_input
        )
    ]

    graph["edges"].append(new_edge)

    if find_cycle(graph):
        graph["edges"].pop()
        raise ValueError("Connection would create a cycle")

    return graph



def disconnect(graph: dict, source: str, target: str, source_output: str = "default", target_input: str = "default") -> dict:
    """Remove one edge, identified by both of its ends (node and input/output name).

    Matched on all four fields rather than just the endpoints, so removing one of two
    connections between the same pair of nodes leaves the other one in place.
    """
    edges = [
        e for e in graph.get("edges", [])
        if not (e.get("source") == source and e.get("target") == target
                and (e.get("source_output") or "default") == source_output
                and (e.get("target_input") or "default") == target_input)
    ]
    return {"nodes": graph.get("nodes", []), "edges": edges}


def swap_nodes(graph: dict, node_a: str, node_b: str) -> dict:
    """Exchange two nodes' places in the pipeline: each takes over the other's edges.

    Reordering a chain by hand would otherwise mean deleting and redrawing every edge on
    both nodes. An edge only carries over when the receiving node declares an input/output of
    the same name: the two processes have different signatures, so a `geometry` input has no
    counterpart on a node that never declared one, and re-attaching it to an invented input
    would produce a graph the executor cannot run. Those edges are dropped rather than
    guessed at - the swap is still the edit that was asked for, minus what cannot exist.

    No cycle check is needed: exchanging two ids is a relabeling, so the result is the
    same graph under different names - minus any dropped edge - and a DAG stays a DAG.
    """
    nodes = graph.get("nodes", [])
    io_names = {
        n.get("id"): {"in": set(n.get("inputs") or []), "out": set(n.get("outputs") or [])}
        for n in nodes
    }
    if node_a == node_b or {node_a, node_b} - io_names.keys():
        raise ValueError("Cannot swap: needs two different nodes, both present in the graph.")

    other = {node_a: node_b, node_b: node_a}
    edges = []
    for edge in graph.get("edges", []):
        moved = dict(edge)
        for side, end, name_key in (("out", "source", "source_output"), ("in", "target", "target_input")):
            if (to := other.get(moved.get(end))) is None:
                continue
            name = moved.get(name_key) or "default"
            if name not in io_names[to][side]:
                break
            moved[end], moved[name_key] = to, name
        else:
            edges.append(moved)

    return {"nodes": nodes, "edges": edges}


def set_input(graph: dict, node_id: str, input: str, value=None) -> dict:
    """Set a literal value for one input, or clear it with `value=None`.

    Static values live in the node's `config`, which is exactly where
    `src.execution.runner._resolve_inputs` looks for an input no edge feeds - so this
    writes nothing new into the schema. An edge into the same input still wins at run time.
    """
    nodes = [dict(n) for n in graph.get("nodes", [])]
    node = next((n for n in nodes if n.get("id") == node_id), None)
    if node is None:
        raise ValueError(f"Cannot set input: '{node_id}' is not a node in the graph.")
    if input in CONFIG_KEYS:
        raise ValueError(f"Cannot set input: '{input}' is a transport setting, not a parameter.")

    config = {k: v for k, v in (node.get("config") or {}).items() if k != input}
    if value is not None:
        config[input] = value
    node["config"] = config
    return {"nodes": nodes, "edges": graph.get("edges", [])}


_OPS = {
    "add_node": add_node,
    "remove_node": remove_node,
    "connect": connect,
    "disconnect": disconnect,
    "set_input": set_input,
    "swap_nodes": swap_nodes,
    "add_top_candidate": add_top_candidate,
}


def apply_build_op(graph: dict, op: str, args: dict) -> dict:
    if op not in _OPS:
        raise ValueError(f"Unknown op '{op}'")
    return _OPS[op](graph, **args)


async def builder_node(state: WorkflowState) -> dict:
    """Manual build step: apply the exact {op, args} instruction the manager planned."""
    step = state.get("step") or {}
    instruction = step.get("instruction") or {}
    graph = state.get("workflow_graph") or {"nodes": [], "edges": []}

    op = instruction.get("op") if isinstance(instruction, dict) else None
    args = instruction.get("args") if isinstance(instruction, dict) else None
    # `args: null` or a non-object leaves the op without its arguments, which apply_build_op reports.
    args = dict(args) if isinstance(args, dict) else {}

    if op == "add_top_candidate":
        # Always use the actual ranked search results from state - never let
        # the LLM invent or reorder candidates for this deterministic op.
        args["candidates"] = state.get("candidate_processes") or []

    try:
        new_graph = apply_build_op(graph, op, args)
    except (ValueError, TypeError) as exc:
        return {
            "decision_history": _log(state, "builder", instruction, error=str(exc)),
        }

    return {
        "workflow_graph": new_graph,
        "decision_history": _log(state, "builder", instruction, result=new_graph),
    }
