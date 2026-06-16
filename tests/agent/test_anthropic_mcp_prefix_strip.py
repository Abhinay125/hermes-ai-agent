"""Tests for Anthropic OAuth tool-name encoding (Claude Code ``mcp__`` convention).

On the OAuth path Hermes encodes every local tool name to Claude Code's
``mcp__`` convention with single underscores doubled (``read_file`` ->
``mcp__read__file``), so no isolated single-underscore ``mcp_`` substring
survives. Single-underscore ``mcp_*`` names look like third-party harness
traffic to Anthropic's OAuth proxy and route an otherwise-valid subscription
request to the extra-usage billing lane. The transport reverses the encoding
on response (``mcp__read__file`` -> ``read_file``), so the round-trip is
registry-independent and lossless — native MCP-server tools registered as
``mcp_<server>_<tool>`` round-trip correctly without a registry lookup.
"""

from __future__ import annotations

from types import SimpleNamespace


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_tool_use_block(name: str, block_id: str = "tc_1", input_data: dict | None = None):
    """Create a fake Anthropic tool_use content block."""
    return SimpleNamespace(
        type="tool_use",
        id=block_id,
        name=name,
        input=input_data or {"query": "test"},
    )


def _make_response(*blocks, stop_reason="end_turn"):
    """Create a fake Anthropic Messages response."""
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        model="claude-sonnet-4",
        usage=SimpleNamespace(input_tokens=100, output_tokens=50),
    )


# ---------------------------------------------------------------------------
# Incoming: transport decode (normalize_response)
# ---------------------------------------------------------------------------

class TestAnthropicOAuthIncomingDecode:
    """The transport reverses the mcp__ encoding on response, deterministically
    and without consulting the tool registry."""

    def _get_transport(self):
        from agent.transports.anthropic import AnthropicTransport
        return AnthropicTransport()

    def test_decodes_encoded_bare_tool(self):
        """``mcp__read__file`` -> ``read_file``."""
        transport = self._get_transport()
        response = _make_response(_make_tool_use_block("mcp__read__file"))
        result = transport.normalize_response(response, strip_tool_prefix=True)
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "read_file"

    def test_decodes_double_encoded_native_mcp_tool(self):
        """A native ``mcp_<server>_<tool>`` is outgoing-encoded to
        ``mcp__mcp__...`` and decodes back to its exact registry name."""
        transport = self._get_transport()
        response = _make_response(
            _make_tool_use_block("mcp__mcp__composio__COMPOSIO__SEARCH__TOOLS")
        )
        result = transport.normalize_response(response, strip_tool_prefix=True)
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "mcp_composio_COMPOSIO_SEARCH_TOOLS"

    def test_legacy_single_prefix_still_stripped(self):
        """Legacy single-underscore ``mcp_`` names (pre-encoding) still strip
        exactly one prefix, registry-independent."""
        transport = self._get_transport()
        response = _make_response(_make_tool_use_block("mcp_unknown_tool"))
        result = transport.normalize_response(response, strip_tool_prefix=True)
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "unknown_tool"

    def test_no_strip_when_flag_false(self):
        """When strip_tool_prefix=False, names are never modified."""
        transport = self._get_transport()
        response = _make_response(_make_tool_use_block("mcp__read__file"))
        result = transport.normalize_response(response, strip_tool_prefix=False)
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "mcp__read__file"

    def test_no_strip_when_not_mcp_prefixed(self):
        """Non-mcp names are untouched regardless of strip flag."""
        transport = self._get_transport()
        response = _make_response(_make_tool_use_block("web_search"))
        result = transport.normalize_response(response, strip_tool_prefix=True)
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "web_search"

    def test_mixed_encoded_tools_same_response(self):
        """Multiple encoded tools in one response each decode correctly."""
        transport = self._get_transport()
        response = _make_response(
            _make_tool_use_block("mcp__read__file", block_id="tc_1"),
            _make_tool_use_block("mcp__mcp__composio__SEARCH", block_id="tc_2"),
            _make_tool_use_block("mcp__terminal", block_id="tc_3"),
        )
        result = transport.normalize_response(response, strip_tool_prefix=True)
        names = [tc.name for tc in result.tool_calls]
        assert names == ["read_file", "mcp_composio_SEARCH", "terminal"]


# ---------------------------------------------------------------------------
# Outgoing: build_anthropic_kwargs encode
# ---------------------------------------------------------------------------

class TestAnthropicOAuthOutgoingEncode:
    """build_anthropic_kwargs encodes tool names to the ``mcp__`` convention on
    the OAuth path, doubling underscores so no single-underscore ``mcp_``
    trigger survives. Non-OAuth paths are untouched."""

    def _build(self, tools, is_oauth=True):
        from agent.anthropic_adapter import build_anthropic_kwargs
        return build_anthropic_kwargs(
            model="claude-sonnet-4-6",
            messages=[{"role": "user", "content": "Hi"}],
            tools=tools,
            max_tokens=4096,
            reasoning_config=None,
            is_oauth=is_oauth,
        )

    def test_oauth_encodes_bare_tool_name(self):
        """OAuth + bare name → mcp__ prefix, underscores doubled."""
        kwargs = self._build([{
            "type": "function",
            "function": {"name": "read_file", "description": "x", "parameters": {}},
        }])
        names = [t["name"] for t in kwargs["tools"]]
        assert names == ["mcp__read__file"]

    def test_oauth_fully_encodes_native_mcp_tool(self):
        """OAuth + native mcp_ name → fully re-encoded so no single-underscore
        ``mcp_`` substring remains (single-underscore names route to extra-usage)."""
        kwargs = self._build([{
            "type": "function",
            "function": {
                "name": "mcp_composio_COMPOSIO_SEARCH_TOOLS",
                "description": "x",
                "parameters": {},
            },
        }])
        names = [t["name"] for t in kwargs["tools"]]
        assert names == ["mcp__mcp__composio__COMPOSIO__SEARCH__TOOLS"]

    def test_oauth_mixed_native_and_bare_tools(self):
        """Mixed: every name encoded to the mcp__ double-underscore convention."""
        kwargs = self._build([
            {"type": "function", "function": {"name": "read_file",
                                               "description": "x", "parameters": {}}},
            {"type": "function", "function": {"name": "mcp_composio_SEARCH",
                                               "description": "y", "parameters": {}}},
            {"type": "function", "function": {"name": "terminal",
                                               "description": "z", "parameters": {}}},
        ])
        names = sorted(t["name"] for t in kwargs["tools"])
        assert names == ["mcp__mcp__composio__SEARCH", "mcp__read__file", "mcp__terminal"]

    def test_non_oauth_path_untouched(self):
        """Non-OAuth requests never get the prefix — schemas pass through as-is."""
        kwargs = self._build([
            {"type": "function", "function": {"name": "read_file",
                                               "description": "x", "parameters": {}}},
            {"type": "function", "function": {"name": "mcp_composio_SEARCH",
                                               "description": "y", "parameters": {}}},
        ], is_oauth=False)
        names = sorted(t["name"] for t in kwargs["tools"])
        assert names == ["mcp_composio_SEARCH", "read_file"]


# ---------------------------------------------------------------------------
# Round-trip: encode(out) then decode(in) is the identity
# ---------------------------------------------------------------------------

class TestAnthropicOAuthRoundTrip:
    """The encode (outgoing) and decode (incoming) sides compose to the
    identity for every tool name — registry-free and lossless."""

    def _get_transport(self):
        from agent.transports.anthropic import AnthropicTransport
        return AnthropicTransport()

    def test_encode_decode_round_trip(self):
        from agent.anthropic_adapter import _encode_oauth_tool_name
        transport = self._get_transport()
        for original in [
            "read_file",
            "terminal",
            "web_search",
            "mcp_composio_COMPOSIO_SEARCH_TOOLS",
            "mcp_composio_SEARCH",
            "skill_manage",
        ]:
            encoded = _encode_oauth_tool_name(original)
            # Anti-detection invariant: every encoded name uses the mcp__
            # double-underscore convention (no isolated single-underscore mcp_).
            assert encoded.startswith("mcp__")
            response = _make_response(_make_tool_use_block(encoded))
            result = transport.normalize_response(response, strip_tool_prefix=True)
            assert result.tool_calls[0].name == original, (
                f"round-trip failed: {original!r} -> {encoded!r} -> "
                f"{result.tool_calls[0].name!r}"
            )

    def test_encode_is_idempotent(self):
        """Encoding an already-encoded name is a no-op (no triple-prefix)."""
        from agent.anthropic_adapter import _encode_oauth_tool_name
        once = _encode_oauth_tool_name("read_file")
        assert _encode_oauth_tool_name(once) == once
