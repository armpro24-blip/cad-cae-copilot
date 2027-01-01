import pytest

from app import runtime
from app.point_result import query, READERS


def test_duplicate_registration_cannot_redirect(monkeypatch):
    monkeypatch.setattr(runtime, "_REGISTRY", {})
    calls = []
    runtime.register_tool("local.edit", lambda *_: calls.append("original") or {})
    with pytest.raises(ValueError, match="Duplicate"):
        runtime.register_tool("local.edit", lambda *_: calls.append("other"))
    with pytest.raises(ValueError, match="Duplicate"), runtime.registering_builtins():
        runtime.register_tool("local.edit", lambda *_: calls.append("other"))
    assert not calls
    runtime.invoke_tool("local.edit", {})
    assert calls == ["original"]


def test_point_is_spatial_not_a_node_number(tmp_path):
    deck, data = tmp_path / "input.inp", tmp_path / "read.dat"
    deck.write_text("*NODE,NSET=A\n7,0,2,0\n8,1,2,0\n*STEP\n*STATIC\n*NODE PRINT,NSET=A\nU\n*END STEP")
    data.write_text("S T E P 1\nINCREMENT 1\ndisplacements (vx,vy,vz) for set A and time 1\n7 0 1 0\n8 0 -2 0")
    q = dict(model="fixture", revision="B", result_path=str(data), deck_path=str(deck),
             xyz=[1, 2, 0], case=1, axis="Y", unit="mm")
    reader = READERS[0]
    for registry in (READERS, (reader,)):
        out = query(q, registry)
        assert (out["node"], out["value"], out["unit"]) == (8, -2, "mm")
        assert out["source"]["availability"] == "available"
    for registry in ((), (reader, reader)):
        assert query(q, registry)["status"] == "error"
    for change in (dict(provider="MYSTRAN"), dict(case=2), dict(unit=""), dict(axis="y"),
                   dict(xyz=[0.99, 2, 0]), dict(overwrite=True), dict(result_path="//host/share/file.dat")):
        assert query(q | change)["status"] == "error"
    deck.write_text("** Units: mm, N, MPa\n" + deck.read_text())
    out = query(q)
    assert out["value"] == -2 and out["source"]["unit_comment"] == "mm N MPa"
    deck.write_text(deck.read_text().replace("8,1", "8,3"))
    assert query(q)["status"] == "error"
    deck.write_text(deck.read_text().replace("8,3", "8,0"))
    assert query(q | dict(xyz=[0, 2, 0]))["status"] == "error"


@pytest.mark.parametrize("reader,comments", [
    (READERS[0], "** m N Pa"),
    (READERS[1], "$ Units: in, lbf, psi"),
    (READERS[0], "** mm N MPa\n** m N Pa"),
    (READERS[1], "$ m N Pa\n$ mm N MPa"),
])
def test_unit_conflicts_precede_result_reader(tmp_path, monkeypatch, reader, comments):
    result, deck = (tmp_path / ("case" + ext) for ext in reader.inputs)
    result.write_bytes(b"invalid")
    deck.write_text(comments)
    monkeypatch.setattr("app.point_result.import_module", lambda *_: pytest.fail("reader invoked"))
    out = query(dict(model="fixture", revision="B", result_path=str(result), deck_path=str(deck),
                     xyz=[1, 2, 0], case=1, axis="Y", unit="mm"))
    assert out["code"] == "bad_input" and "unit" in out["message"].lower()


@pytest.mark.parametrize("failure", ["lost", "denied", "offline", "local_point"])
def test_backend_boundary(monkeypatch, failure):
    import asyncio
    import json
    from urllib.error import HTTPError

    from app import mcp_server as ms

    calls = []

    def forward(*args):
        calls.append("forward")
        if failure == "offline":
            raise ms._BackendOffline("preflight failed")
        if failure == "denied":
            raise HTTPError("http://localhost", 403, "denied", {}, None)
        raise TimeoutError("reply lost")

    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.setenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", "0")
    monkeypatch.setattr(ms, "_BACKEND_URL", "http://localhost")
    monkeypatch.setattr(ms, "_forward_to_backend", forward)
    monkeypatch.setattr(runtime, "invoke_tool", lambda *a, **k: calls.append("local") or {"status": "ok"})
    server = ms._build_mcp_server()
    args = {"point_query": {}} if failure == "local_point" else {"project_id": "project"}
    result = asyncio.run(server.call_tool("cae_extract_solver_results", args))
    response = json.loads(getattr(result, "content", result)[0].text)
    if failure in ("lost", "denied"):
        assert response["code"] == "forward_failed"
        assert calls == ["forward"]
    else:
        assert calls == (["local"] if failure == "local_point" else ["forward", "local"])
