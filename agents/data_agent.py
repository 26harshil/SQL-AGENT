import os
import sys
import uuid

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph

from agents.database_operations import database_operations_agent
from agents.etl_analyst import etl_analyst
from agents.sql_analyst import sql_analyst
from models.schema import DataAgentSchema, RouterSchema
from utils.llm_picks import pick_llm


llm = pick_llm("low")
llm_router = llm.with_structured_output(RouterSchema)


def router_node(state: DataAgentSchema) -> dict:
    message = state.messages[-1].content
    router_prompt = f"""
Classify the user's request into exactly one route:
- `sql`: Read-only analytical questions, aggregations, lookups, or SELECT queries against the ride-sharing PostgreSQL database.
- `database_write`: Requests to INSERT, UPDATE, or DELETE records in the PostgreSQL database (including JOIN-based writes).
- `etl`: External REST API extraction and Pandas data file transformations.
- `clarify`: Requests that are too ambiguous to route safely without clarification.

If `clarify`, provide a concise `clarification_question`.

User Request:
{message}
""".strip()

    route_response = llm_router.invoke(router_prompt)
    if hasattr(route_response, "model_dump"):
        resp_dict = route_response.model_dump()
    else:
        resp_dict = dict(route_response)

    return {
        "route_response": resp_dict["answer"],
        "clarification_question": resp_dict.get("clarification_question", ""),
    }


def etl_node(state: DataAgentSchema) -> dict:
    message = state.messages[-1].content
    response = etl_analyst.invoke({"messages": [HumanMessage(content=message)]})
    return {"messages": [response]}


def sql_node(state: DataAgentSchema) -> dict:
    message = state.messages[-1].content
    input_schema = {
        "messages": [],
        "user_question": f"{message}",
        "curated_ques": "",
        "prompt_query_context": "",
        "generated_sql_query": "",
        "is_safe": "No",
        "comments": "",
        "sql_query_execution_result": "",
        "final_answer": "",
    }
    response = sql_analyst.invoke(input_schema)
    return {"messages": [response]}


def db_ops_node(state: DataAgentSchema) -> dict:
    message = state.messages[-1].content
    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}
    result = database_operations_agent.invoke(
        {"user_question": message, "thread_id": thread_id},
        config=config,
    )
    if "__interrupt__" in result:
        payload = result["__interrupt__"][0].value
        summary = (
            f"Human approval required for {payload.get('operation_type')} on "
            f"'{payload.get('target_table')}' (approval_id={payload.get('approval_id')}, "
            f"affected_rows={payload.get('affected_row_count')})."
        )
        return {
            "mutation_result": {"status": "PENDING_APPROVAL", "thread_id": thread_id, "interrupt": payload},
            "messages": [AIMessage(content=summary)],
        }

    final_msg = result.get("final_answer", "Database operation workflow completed.")
    return {
        "mutation_result": result,
        "messages": [AIMessage(content=final_msg)],
    }


def clarify_node(state: DataAgentSchema) -> dict:
    question = state.clarification_question or (
        "Could you clarify whether you want to query data (read-only), modify records, or run an ETL pipeline?"
    )
    return {"messages": [AIMessage(content=question)]}


def route_edge(state: DataAgentSchema) -> str:
    if state.route_response == "sql":
        return "sql_node"
    if state.route_response == "database_write":
        return "db_ops_node"
    if state.route_response == "etl":
        return "etl_node"
    if state.route_response == "clarify":
        return "clarify_node"
    raise ValueError(f"Invalid route response: {state.route_response}")


data_agent_graph = StateGraph(DataAgentSchema)
data_agent_graph.add_node("router_node", router_node)
data_agent_graph.add_node("etl_node", etl_node)
data_agent_graph.add_node("sql_node", sql_node)
data_agent_graph.add_node("db_ops_node", db_ops_node)
data_agent_graph.add_node("clarify_node", clarify_node)

data_agent_graph.add_edge(START, "router_node")
data_agent_graph.add_conditional_edges(
    "router_node",
    route_edge,
    {
        "sql_node": "sql_node",
        "db_ops_node": "db_ops_node",
        "etl_node": "etl_node",
        "clarify_node": "clarify_node",
    },
)
data_agent_graph.add_edge("etl_node", END)
data_agent_graph.add_edge("sql_node", END)
data_agent_graph.add_edge("db_ops_node", END)
data_agent_graph.add_edge("clarify_node", END)

data_agent = data_agent_graph.compile()
