"""Agent tests. Every model call is mocked: no network, no API key."""
import json
from types import SimpleNamespace

import pytest

import agent
import config
import tools


@pytest.fixture(autouse=True)
def fast(data_dir, monkeypatch):
    tools.use_data(data_dir)
    monkeypatch.setattr(config, "REQUEST_DELAY_SECONDS", 0)


class FakeClient:
    """Plays back a script of responses: a list of tool calls, a JSON string, or an exception."""
    def __init__(self, script):
        self.script, self.calls = list(script), 0
        self.models = self

    def generate_content(self, model, contents, config):
        self.calls += 1
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, list):
            calls = [SimpleNamespace(name=n, args=a) for n, a in step]
            return SimpleNamespace(function_calls=calls, text=None,
                                   candidates=[SimpleNamespace(content=agent.types.Content(role="model", parts=[]))])
        return SimpleNamespace(function_calls=None, text=step,
                               candidates=[SimpleNamespace(content=agent.types.Content(role="model", parts=[]))])


def candidate(**over):
    c = {"issue_id": "C001", "type": "conflict", "entity": "Heart", "field": "genre",
         "value_a": "Hard Rock", "value_b": "Pop", "suggested_fix": "Hard Rock",
         "rules": ["systems_disagree"], "authoritative": False, "b_entity": "Heart"}
    return {**c, **over}


def proposal(**over):
    p = {"classification": "conflict", "proposed_fix": "Hard Rock", "confidence": 0.95,
         "evidence": [{"source": "compare_records", "detail": "A says Hard Rock, B says Pop"}],
         "reasoning": "Catalog is the system of record."}
    return json.dumps({**p, **over})


def run(script, cand=None):
    client = FakeClient(script)
    return agent.investigate_candidate(agent.build_graph(client), cand or candidate()), client


def test_tool_call_then_valid_json_is_recommended():
    result, client = run([[("compare_records", {"entity": "Heart"})], "no more tools", proposal()])
    assert result["status"] == "recommended"
    assert result["proposed_fix"] == "Hard Rock"
    assert result["tool_log"] == [{"tool": "compare_records", "args": {"entity": "Heart"}}]


def test_low_confidence_is_escalated():
    result, _ = run(["done", proposal(confidence=0.6)])
    assert result["status"] == "escalated"


def test_needs_human_is_escalated_even_when_confident():
    result, _ = run(["done", proposal(proposed_fix="needs_human", confidence=0.99)])
    assert result["status"] == "escalated"


def test_invalid_json_twice_goes_to_a_human():
    result, client = run(["done", "not json", '{"classification": "conflict"}'])
    assert result["status"] == "escalated"
    assert result["proposed_fix"] == "needs_human"
    assert "invalid_json" in result["route_reason"] and "twice" in result["route_reason"]


def test_model_error_twice_goes_to_a_human():
    result, _ = run([RuntimeError("boom"), RuntimeError("boom again")])
    assert result["status"] == "escalated"
    assert result["route_reason"].startswith("model_error")


def test_agent_cannot_dismiss_an_authoritative_policy_hit():
    cand = candidate(type="policy_violation", field="formed_year", value_a="1973", value_b="2099",
                     suggested_fix="1973", authoritative=True)
    result, _ = run(["done", proposal(classification="false_alarm", proposed_fix="no_change")], cand)
    assert result["classification"] == "policy_violation"
    assert result["status"] == "escalated"
    assert "authoritative" in result["route_reason"]


def test_agent_cannot_propose_a_value_that_breaks_policy():
    cand = candidate(type="policy_violation", field="formed_year", value_a="", value_b="2099",
                     suggested_fix="needs_human", authoritative=True)
    result, _ = run(["done", proposal(classification="policy_violation", proposed_fix="2098")], cand)
    assert result["proposed_fix"] == "needs_human" and result["status"] == "escalated"


def test_false_alarm_on_soft_flag_can_be_recommended():
    cand = candidate(type="policy_violation", field="formed_year", value_a="1927", value_b="1927",
                     suggested_fix="needs_human", rules=["unusual_early_year"], entity="The Carter Family")
    result, _ = run(["done", proposal(classification="false_alarm", proposed_fix="anything", confidence=0.9)], cand)
    assert (result["classification"], result["proposed_fix"], result["status"]) == ("false_alarm", "no_change", "recommended")


def test_tools_are_read_only_and_never_see_the_answer_key(data_dir):
    before = {f.name: f.read_bytes() for f in data_dir.glob("*.csv")}
    tools.lookup_record("catalog", "The Clash")
    tools.compare_records("Mick Jones")
    tools.search_similar_names("Nirvana")
    tools.get_policy("formed_year")
    assert before == {f.name: f.read_bytes() for f in data_dir.glob("*.csv")}
    assert "answer_key" not in json.dumps(tools._store, default=str)


def test_catalog_source_disagreement_always_goes_to_a_human():
    cand = candidate(entity="The Clash", b_entity="The Clash", value_a="Reggae", value_b="Punk Rock",
                     suggested_fix="Reggae")
    result, _ = run(["done", proposal(proposed_fix="Reggae", confidence=1.0)], cand)
    assert result["proposed_fix"] == "needs_human" and result["status"] == "escalated"
    assert "source rows disagree" in result["route_reason"]


def test_invented_value_goes_to_a_human():
    result, _ = run(["done", proposal(proposed_fix="Yacht Rock", confidence=0.99)])
    assert result["proposed_fix"] == "needs_human" and result["status"] == "escalated"
    assert "does not appear" in result["route_reason"]


def test_value_found_by_a_tool_is_allowed():
    cand = candidate(type="missing", value_a="", value_b="", suggested_fix="needs_human")
    result, _ = run([[("compare_records", {"entity": "Heart"})], "done",
                     proposal(classification="missing", proposed_fix="Rock Music")], cand)
    assert result["status"] == "recommended"


def test_bad_tool_arguments_do_not_crash_the_run():
    result, _ = run([[("lookup_record", {"wrong_arg": "x"})], "done", proposal()])
    assert result["status"] == "recommended"


def test_remove_is_only_allowed_for_orphans():
    cand = candidate(type="duplicate", entity="Alice Cooper ~ Calico Cooper", field="artist_name",
                     value_a="", value_b="Alice Cooper | Calico Cooper", suggested_fix="needs_human")
    result, _ = run(["done", proposal(classification="orphan", proposed_fix="remove")], cand)
    assert result["proposed_fix"] == "needs_human" and result["status"] == "escalated"


def test_pair_entities_get_explained_to_the_model():
    cand = candidate(type="duplicate", entity="Alice Cooper ~ Calico Cooper", field="artist_name",
                     value_a="", value_b="Alice Cooper | Calico Cooper", suggested_fix="needs_human")
    client = FakeClient(["done", proposal(classification="false_alarm", proposed_fix="no_change")])
    seen = []
    original = client.generate_content
    client.generate_content = lambda **kw: (seen.append(kw["contents"]), original(**kw))[1]
    client.models = client
    agent.investigate_candidate(agent.build_graph(client), cand)
    assert "PAIR of names" in seen[0][0].parts[0].text


def test_name_collisions_always_go_to_a_human():
    cand = candidate(type="suspected_collision", entity="Mick Jones", field="identity", value_a="",
                     value_b="Spooky Tooth (1967), The Clash (1976)", suggested_fix="needs_human",
                     rules=["name_spans_distant_bands"])
    result, _ = run(["done", proposal(classification="false_alarm", proposed_fix="no_change", confidence=1.0)], cand)
    assert result["status"] == "escalated" and result["proposed_fix"] == "needs_human"
    assert result["classification"] == "suspected_collision"
    assert "always go to a human" in result["route_reason"] and "leaned false_alarm" in result["route_reason"]
