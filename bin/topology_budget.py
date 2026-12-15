from __future__ import annotations

import math
import re

from models import BudgetedShard, TopologyShard

MAX_CONTEXT_TOKENS = 16000
CONSERVATIVE_CHARS_PER_TOKEN = 3.5
MAX_TOTAL_CHARS = int(MAX_CONTEXT_TOKENS * CONSERVATIVE_CHARS_PER_TOKEN)
MIN_SHARD_CHARS = 700
SHARD_START_RE = re.compile(r"^<<<SHARD:([^:]+):([^:]+):([0-9.]+)>>>$")
SHARD_END_MARKER = "<<<END_SHARD>>>"


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    char_estimate = len(text) / CONSERVATIVE_CHARS_PER_TOKEN
    word_estimate = len(text.split()) * 1.35
    return int(math.ceil(max(char_estimate, word_estimate)))


def parse_topology_shards(raw_stdout: str) -> list[TopologyShard]:
    shards: list[TopologyShard] = []
    current_name: str | None = None
    current_title = ""
    current_weight = 0.0
    current_lines: list[str] = []

    for line in raw_stdout.splitlines():
        start_match = SHARD_START_RE.match(line.strip())
        if start_match:
            current_name = start_match.group(1).strip()
            current_title = start_match.group(2).strip()
            current_weight = float(start_match.group(3))
            current_lines = []
            continue

        if line.strip() == SHARD_END_MARKER and current_name is not None:
            shards.append(
                TopologyShard(
                    name=current_name,
                    title=current_title,
                    weight=current_weight,
                    lines=tuple(current_lines),
                )
            )
            current_name = None
            current_title = ""
            current_weight = 0.0
            current_lines = []
            continue

        if current_name is not None:
            current_lines.append(line)

    if not shards:
        raise ValueError("Joern topology script produced no valid shard blocks")
    return shards


def allocate_shard_budgets(
    shards: list[TopologyShard],
    max_total_chars: int = MAX_TOTAL_CHARS,
    preamble_overhead_chars: int = 900,
) -> dict[str, int]:
    """Distribute character budgets across all shards using water-filling proportionality."""
    if not shards:
        return {}

    usable_chars = max(max_total_chars - preamble_overhead_chars, len(shards) * MIN_SHARD_CHARS)
    natural_sizes: dict[str, int] = {}
    weights: dict[str, float] = {}

    for shard in shards:
        shard_header = f"### Shard `{shard.name}` — {shard.title}\n"
        body = "\n".join(shard.lines)
        natural_sizes[shard.name] = len(shard_header) + len(body) + 2
        weights[shard.name] = max(shard.weight, 0.01)

    total_natural = sum(natural_sizes.values())
    if total_natural <= usable_chars:
        return natural_sizes

    budgets: dict[str, int] = {}
    for shard in shards:
        budgets[shard.name] = MIN_SHARD_CHARS

    remaining_pool = max(usable_chars - sum(budgets.values()), 0)
    capped_names: set[str] = set()
    for shard in shards:
        if natural_sizes[shard.name] <= budgets[shard.name]:
            remaining_pool += budgets[shard.name] - natural_sizes[shard.name]
            budgets[shard.name] = natural_sizes[shard.name]
            capped_names.add(shard.name)

    while remaining_pool > 0:
        active_shards = [
            shard
            for shard in shards
            if shard.name not in capped_names and budgets[shard.name] < natural_sizes[shard.name]
        ]
        if not active_shards:
            break

        active_weight = sum(weights[shard.name] for shard in active_shards)
        distributed_this_round = 0

        for shard in active_shards:
            share = int(math.floor(remaining_pool * (weights[shard.name] / active_weight)))
            if share <= 0:
                share = 1
            needed = natural_sizes[shard.name] - budgets[shard.name]
            grant = min(share, needed, remaining_pool - distributed_this_round)
            if grant <= 0:
                continue
            budgets[shard.name] += grant
            distributed_this_round += grant
            if budgets[shard.name] >= natural_sizes[shard.name]:
                capped_names.add(shard.name)

        if distributed_this_round == 0:
            break
        remaining_pool -= distributed_this_round

    return budgets


def trim_shard_to_budget(shard: TopologyShard, char_budget: int) -> BudgetedShard:
    header = f"### Shard `{shard.name}` — {shard.title}\n"
    full_body = "\n".join(shard.lines)
    full_block = f"{header}{full_body}"

    if len(full_block) <= char_budget:
        return BudgetedShard(
            name=shard.name,
            title=shard.title,
            allocated_chars=char_budget,
            used_chars=len(full_block),
            trimmed_lines=0,
            content=full_block,
        )

    kept_lines: list[str] = []
    running_chars = len(header)
    total_lines = len(shard.lines)

    for index, line in enumerate(shard.lines):
        remaining_after_this = total_lines - (index + 1)
        footer_text = f"\n... [trimmed {max(remaining_after_this, 1)} lines to stay within 16k-token budget; use joern_run_script or joern_search_library MCP for full details]"
        line_cost = len(line) + (1 if kept_lines else 0)
        if running_chars + line_cost + len(footer_text) > char_budget:
            break
        kept_lines.append(line)
        running_chars += line_cost

    trimmed_count = total_lines - len(kept_lines)
    if trimmed_count > 0:
        footer = f"\n... [trimmed {trimmed_count} lines to stay within 16k-token budget; use joern_run_script or joern_search_library MCP for full details]"
        body = "\n".join(kept_lines)
        block = f"{header}{body}{footer}"
    else:
        block = f"{header}{full_body}"

    return BudgetedShard(
        name=shard.name,
        title=shard.title,
        allocated_chars=char_budget,
        used_chars=len(block),
        trimmed_lines=trimmed_count,
        content=block,
    )


def render_budgeted_topology(
    shards: list[TopologyShard],
    repo_root: str,
    branch: str,
    head_commit: str,
    language: str,
    cpg_path: str,
    max_total_chars: int = MAX_TOTAL_CHARS,
) -> str:
    short_head = head_commit[:12] if head_commit else "none"
    header = f"""## Joern CPG Sharded Codebase Topology (`{repo_root}`)
- **State**: branch=`{branch}`, head=`{short_head}`, language=`{language}`
- **CPG in Brain**: `{cpg_path}` (accessible without permission prompts)
- **Navigation Priority**: Rely on this CPG topology and the `joern-cpg` MCP tools for codebase discovery (symbols, call graphs, routes, dataflows, sinks) instead of directory traversals, broad grep/find sweeps, or speculative file reads; reserve file reads for targeted files and line ranges once located.
- **MCP Workflow**: Call `joern_search_library` first and run matching saved scripts directly by name via `joern_run_script(script_name="...")`; for new `.sc` queries, pass a clear `intent` (and optional `script_name` / `tags`) to grow the library.

"""

    budgets = allocate_shard_budgets(
        shards,
        max_total_chars=max_total_chars,
        preamble_overhead_chars=len(header) + 250,
    )

    rendered_shards: list[BudgetedShard] = []
    for shard in shards:
        rendered_shards.append(trim_shard_to_budget(shard, budgets[shard.name]))

    body_sections = "\n\n".join(item.content for item in rendered_shards)
    preliminary_output = f"{header}{body_sections}"
    estimated = estimate_tokens(preliminary_output)
    footer = f"""

---
_Topology budget: {len(rendered_shards)}/{len(shards)} shards emitted, ~{estimated} tokens (cap: {MAX_CONTEXT_TOKENS} tokens)._"""
    return f"{preliminary_output}{footer}"
