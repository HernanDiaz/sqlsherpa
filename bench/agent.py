"""Bucle de agente idéntico para todos los brazos. Solo cambian las herramientas MCP.

Es un bucle manual sobre la Messages API (no el tool runner) porque el
benchmark necesita el consumo de tokens de cada paso y un límite de pasos propio.
"""
import anthropic

SYSTEM = (
    "You answer questions about a PostgreSQL database by writing one SQL query. "
    "The query must return only the columns the question asks for, in that order. "
    "Use the available tools to explore the database as needed; do not guess table or column names. "
    "When you have the final query, call submit_sql with it. Submit exactly once."
)

SUBMIT_TOOL = {
    "name": "submit_sql",
    "description": "Submit the final PostgreSQL query that answers the question. Ends the task.",
    "input_schema": {
        "type": "object",
        "properties": {"sql": {"type": "string", "description": "The final SQL query."}},
        "required": ["sql"],
        "additionalProperties": False,
    },
}

# Un resultado mayor rompería la petición por tamaño de contexto. Se recorta y
# se registra, para que el fallo sea medible en vez de un error de la API.
MAX_TOOL_RESULT_CHARS = 400_000


def build_prompt(task: dict) -> str:
    prompt = f"Question: {task['question']}"
    if task.get("evidence"):
        prompt += f"\nHint: {task['evidence']}"
    return prompt


async def run_task(client, mcp, task: dict, model: str, effort: str, max_steps: int) -> dict:
    """Resuelve una tarea. Devuelve la consulta enviada y las métricas de consumo."""
    tools = mcp.anthropic_tools + [SUBMIT_TOOL]
    messages = [{"role": "user", "content": build_prompt(task)}]
    out = {
        "status": "max_steps", "sql": None, "steps": 0, "tool_calls": 0, "tool_errors": 0,
        "truncated_results": 0, "input_tokens": 0, "output_tokens": 0, "tool_result_chars": 0,
    }
    nudged = False

    for _ in range(max_steps):
        try:
            response = await client.messages.create(
                model=model,
                max_tokens=16000,
                system=SYSTEM,
                tools=tools,
                messages=messages,
                output_config={"effort": effort},
            )
        except anthropic.BadRequestError as e:  # p. ej. contexto excedido
            out.update(status="api_error", error=f"400: {e.message}")
            break
        except anthropic.RateLimitError as e:
            out.update(status="api_error", error=f"429: {e.message}")
            break
        except anthropic.APIStatusError as e:
            out.update(status="api_error", error=f"{e.status_code}: {e.message}")
            break
        except anthropic.APIConnectionError as e:
            out.update(status="api_error", error=f"conexión: {e}")
            break

        out["steps"] += 1
        usage = response.usage
        out["input_tokens"] += (
            usage.input_tokens
            + (usage.cache_creation_input_tokens or 0)
            + (usage.cache_read_input_tokens or 0)
        )
        out["output_tokens"] += usage.output_tokens

        if response.stop_reason in ("refusal", "max_tokens"):
            out["status"] = response.stop_reason
            break

        # El contenido se reenvía íntegro: incluye los bloques de razonamiento.
        messages.append({"role": "assistant", "content": response.content})
        tool_uses = [b for b in response.content if b.type == "tool_use"]

        if not tool_uses:
            if nudged:
                out["status"] = "no_submit"
                break
            nudged = True
            messages.append({"role": "user", "content": "Call submit_sql with your final query."})
            continue

        results = []
        for block in tool_uses:
            if block.name == "submit_sql":
                out["sql"] = block.input.get("sql")
                out["status"] = "submitted"
                continue
            out["tool_calls"] += 1
            try:
                text, is_error = await mcp.call(block.name, block.input)
            except Exception as e:  # fallo del propio servidor MCP
                text, is_error = f"Tool failed: {e}", True
            out["tool_errors"] += int(is_error)
            if len(text) > MAX_TOOL_RESULT_CHARS:
                out["truncated_results"] += 1
                text = text[:MAX_TOOL_RESULT_CHARS] + "\n[result truncated by the benchmark harness]"
            out["tool_result_chars"] += len(text)
            results.append({
                "type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": is_error,
            })

        if out["status"] == "submitted":
            break
        messages.append({"role": "user", "content": results})

    return out


async def tool_definition_tokens(client, mcp, model: str) -> int | None:
    """Tokens que cuestan las definiciones de herramientas del brazo, antes de la primera consulta."""
    probe = [{"role": "user", "content": "x"}]
    try:
        with_tools = await client.messages.count_tokens(
            model=model, messages=probe, tools=mcp.anthropic_tools
        )
        without = await client.messages.count_tokens(model=model, messages=probe)
        return with_tools.input_tokens - without.input_tokens
    except anthropic.APIError:
        return None
