"""The public tool catalog. Listing tools must not initialize search dependencies."""

from __future__ import annotations

from functools import cached_property


def _string(size: int) -> dict:
    return {"type": "string", "minLength": 1, "maxLength": size}


def _strings(size: int, count: int) -> dict:
    return {"type": "array", "items": _string(size), "maxItems": count}


def _integer(low: int, high: int) -> dict:
    return {"type": "integer", "minimum": low, "maximum": high}


def _enum(*values: str) -> dict:
    return {"type": "string", "enum": list(values)}


def _tool(name: str, description: str, required: str, **fields: dict) -> dict:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": fields,
            "required": [required],
            "additionalProperties": False,
        },
    }


REGION = {**_string(20), "pattern": "^[A-Za-z-]{2,20}$"}
DOMAINS = _strings(253, 50)
BOOLEAN = {"type": "boolean"}
STRATEGIES = ("widen_adjacent", "mine_hubs", "bridge_language", "deepen_terms")
VIEWS = ("summary", "terms", "hubs", "passages", "document", "markdown", "expired", "coverage")

TOOLS = [
    _tool(
        "search_frontier",
        "Start a progressive search. Inspect ev_ for full evidence or expand fr_.",
        "goal",
        goal=_string(1000),
        region=REGION,
        langs={
            "type": "array",
            "maxItems": 8,
            "items": {**_string(20), "pattern": "^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$"},
        },
        temporality=_enum("evergreen", "versioned", "live_window"),
        authority=_enum("primary_official", "community_voice", "balanced"),
        discovery_mode=_enum("known_vocab", "fuzzy_vocab", "seed_neighborhood"),
        queries=_strings(1000, 5),
        hyde=_string(4000),
        must_be_active=BOOLEAN,
        freshness_days=_integer(1, 3650),
        target_yield=_integer(1, 20),
        auto_rings=_integer(0, 2),
        exclude_domains=DOMAINS,
        include_domains=DOMAINS,
        time_budget_s={"type": "number", "minimum": 2.0, "maximum": 30.0},
    ),
    _tool(
        "expand_frontier",
        "Widen a retained frontier using new queries or discovered signals.",
        "frontier_id",
        frontier_id=_string(64),
        next_queries=_strings(1000, 5),
        strategy=_enum(*STRATEGIES),
        extra_sources=_strings(40, 12),
        relax_constraints={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "must_be_active": BOOLEAN,
                "freshness_days": {**_integer(1, 3650), "type": ["integer", "null"]},
                "exclude_domains": DOMAINS,
            },
        },
        time_budget_s={"type": "number", "minimum": 2.0, "maximum": 30.0},
    ),
    _tool(
        "find_similar",
        "Find related pages from a seed URL or passage using links and local ranking.",
        "target",
        target=_string(12000),
        region=REGION,
        focus=_string(1000),
        exclude_same_domain=BOOLEAN,
        max_results=_integer(1, 20),
    ),
    _tool(
        "verify_urls",
        "Read URLs in parallel for source excerpts, dates and useful links. Can follow hub links.",
        "urls",
        urls=_strings(4096, 50),
        goal=_string(1000),
        region=REGION,
        temporality=_enum("evergreen", "versioned", "live_window"),
        must_be_active=BOOLEAN,
        freshness_days=_integer(1, 3650),
        expand_hubs=BOOLEAN,
        max_hub_children=_integer(0, 30),
        enrich_facts=BOOLEAN,
        include_domains=DOMAINS,
        exclude_domains=DOMAINS,
        time_budget_s={"type": "number", "minimum": 2.0, "maximum": 45.0},
    ),
    _tool(
        "inspect_evidence",
        "Read retained evidence offline. Use url for a document; paginate with offset and limit.",
        "handle_id",
        handle_id=_string(64),
        view=_enum(*VIEWS),
        url=_string(4096),
        query=_string(1000),
        offset=_integer(0, 10000000),
        limit=_integer(1, 100),
    ),
]

TOOL_BY_NAME = {tool["name"]: tool for tool in TOOLS}


def _first_unencodable(value: object, path: str = "arguments") -> str | None:
    """Return the path of the first string that is not valid UTF-8 text, if any."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return path
        return None
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, list | tuple):
        items = enumerate(value)
    else:
        return None
    for key, item in items:
        child = path + "." + str(key) if path != "arguments" else str(key)
        if found := _first_unencodable(item, child):
            return found
    return None


TOOL_MODES: dict[str, tuple[str, ...]] = {
    "full": (
        "search_frontier",
        "expand_frontier",
        "find_similar",
        "verify_urls",
        "inspect_evidence",
    ),
    "search": ("search_frontier", "expand_frontier", "find_similar", "inspect_evidence"),
    "verify": ("verify_urls", "inspect_evidence"),
}


VERIFY_PROFILE_DEFAULTS = {"expand_hubs": False, "time_budget_s": 5.0}


def tools_for_mode(mode: str = "full") -> list[dict]:
    """Return the MCP tool list exposed by a server profile."""
    names = TOOL_MODES.get(mode)
    if names is None:
        raise ValueError(f"Unknown MCP server mode: {mode}")
    tools = [tool for tool in TOOLS if tool["name"] in names]
    if mode == "verify":
        tool = TOOL_BY_NAME["verify_urls"]
        schema = tool["inputSchema"]
        properties = schema["properties"]
        tools[0] = {
            **tool,
            "description": "Read the relevant URLs from an existing search when excerpts, dates or source facts are missing.",
            "inputSchema": {
                **schema,
                "properties": {
                    **properties,
                    **{
                        name: {**properties[name], "default": default}
                        for name, default in VERIFY_PROFILE_DEFAULTS.items()
                    },
                },
            },
        }
    return tools


class Runtime:
    """One local store and model per stdio session or CLI command."""

    def __init__(self, ephemeral: bool = False):
        self.ephemeral = ephemeral

    @cached_property
    def store(self):
        from prism_search.store import PrismStore

        return PrismStore(ephemeral=self.ephemeral)

    @cached_property
    def embedder(self):
        from prism_search.embedder import PrismEmbedder

        return PrismEmbedder()

    def close(self) -> None:
        if "store" in self.__dict__:
            self.store.close()

    async def call(self, name: str, args: dict, *, render: str | None = None) -> dict:
        """Run a tool after MCP schema validation.

        ``render`` is a local-only option (CLI, SDK, ``PRISM_RENDER``). It is not part of the
        MCP schema, so a host model or page text cannot switch the headless browser on.
        """
        from jsonschema import Draft202012Validator

        from prism_search.contracts import ErrorCode, PrismError

        if bad_path := _first_unencodable(args):
            raise PrismError(
                ErrorCode.BAD_INPUT,
                f"Invalid {bad_path}: text contains a lone UTF-16 surrogate and cannot be encoded",
            )
        errors = Draft202012Validator(TOOL_BY_NAME[name]["inputSchema"]).iter_errors(args)
        error = next(errors, None)
        if error:
            path = ".".join(map(str, error.path)) or "arguments"
            raise PrismError(ErrorCode.BAD_INPUT, f"Invalid {path}: {error.message[:200]}")
        if name == "inspect_evidence":
            from prism_search.evidence import inspect_evidence

            return inspect_evidence(store=self.store, **args)
        if name == "verify_urls":
            from prism_search.pipelines.verify import verify_urls

            envelope = await verify_urls(
                store=self.store, embedder=self.embedder, render=render, **args
            )
            return envelope.model_dump(mode="json", exclude_none=True)
        if name == "find_similar":
            from prism_search.pipelines.similar import find_similar

            handler = find_similar
        else:
            from prism_search.pipelines.frontier import expand_frontier, search_frontier

            handler = search_frontier if name == "search_frontier" else expand_frontier
        envelope = await handler(store=self.store, embedder=self.embedder, **args)
        return envelope.model_dump(mode="json", exclude_none=True)
