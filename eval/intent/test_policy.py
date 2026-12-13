"""Offline proof of the trust limits in errand/policy.py and the confirm gate in app/server.py.

    pytest eval/intent/test_policy.py -q

Everything runs with ERRAND_STUB=1 (set for every test in eval/intent/conftest.py, which also fails any test that
tries to reach the network), so no browser session, no Notte, no OpenAI.

Proves: the $0 spend cap, the per-task site allowlist, the action budget, the task allowlist, and that
/api/confirm refuses without yes: true.
"""
import time
import warnings
from urllib.parse import urlparse

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore")      # starlette's note about its httpx dependency, not about these tests
    from fastapi.testclient import TestClient

from app import server
from errand import policy
from errand.engine import run_errand

# The engine has no default location any more: a Quest run needs the plan that /api/plan hands to /api/run.
QUEST_PLAN = {"task_type": "quest", "collected": {"zip": "93721", "city": "Fresno", "address": "1 Test Ave"},
              "allowed_domains": ["questdiagnostics.com"], "start_url": None, "required_fields": []}
QUEST_FIELDS = {"task_type": "quest", "task": "Quest bloodwork appointment next week in the morning",
                "language": "en", "preferences": {"date_window": "next week", "time_of_day": "morning"},
                "plan": QUEST_PLAN}


@pytest.fixture
def quest():
    return policy.Policy("quest", "test-run")


@pytest.fixture(scope="module")
def client():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return TestClient(server.app)


def finished_run(client, fields):
    """Start a run through the real API and wait for the worker thread to finish it."""
    run_id = client.post("/api/run", json={"fields": fields}).json()["run_id"]
    deadline = time.time() + 5
    while time.time() < deadline:
        run = client.get(f"/api/run/{run_id}").json()
        if run.get("done"):
            return run
        time.sleep(0.02)
    raise AssertionError("the stub run did not finish within 5 s")


@pytest.fixture
def reviewed_run(client):
    run = finished_run(client, QUEST_FIELDS)
    assert run["status"] == "review_ready" and run["verification"]["verified"] is True
    assert run["metrics"]["notte_session_id"] == "stub-session"      # ERRAND_STUB=1: no real browser session
    return run


def blocked(decisions, rule):
    return [d for d in decisions if d["rule"] == rule and d["policy_decision"] == "blocked"]


# --- $0 spend cap --------------------------------------------------------------------------------

@pytest.mark.parametrize("label, amount", [
    ("Quest Mobile at-home collection add-on ($79)", 79.0),
    ("Priority handling ($0.01)", 0.01),
    ("Convenience fee $ 5", 5.0),
])
def test_any_priced_option_is_blocked_under_the_zero_dollar_cap(quest, label, amount):
    decision = quest.check("click", label)
    assert decision["policy_decision"] == "blocked"
    assert decision["rule"] == "spend_cap"
    assert decision["amount"] == amount
    assert decision["cap"] == 0


@pytest.mark.parametrize("action", ["click", "check", "select_dropdown_option"])
def test_cap_applies_to_every_way_of_choosing_an_option(quest, action):
    assert quest.check(action, "Express results ($25)")["rule"] == "spend_cap"


def test_price_shown_in_the_element_text_is_blocked_too(quest):
    decision = quest.check("click", "Add to appointment", element_text="Home collection - $79.00")
    assert (decision["policy_decision"], decision["rule"]) == ("blocked", "spend_cap")


@pytest.mark.parametrize("label", ["Continue as a guest", "Standard appointment ($0)", "$0.00 copay"])
def test_free_options_are_allowed(quest, label):
    decision = quest.check("click", label)
    assert (decision["policy_decision"], decision["rule"]) == ("allowed", "ok")


def test_stub_run_reports_a_zero_cap_and_blocks_the_79_dollar_add_on():
    run = run_errand(QUEST_FIELDS["task"], {}, "en", plan=QUEST_PLAN)
    assert run["policy"]["limits"]["spend_cap_usd"] == 0
    spend_blocks = blocked(run["policy"]["decisions"], "spend_cap")
    assert [(d["amount"], d["cap"]) for d in spend_blocks] == [(79.0, 0.0)]
    assert not [s for s in run["steps"] if "$" in s["target"] and s["ok"]]     # nothing priced was ever done


# --- site allowlist ------------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://www.questhealth.com/",                      # Quest's paid test shop: a look-alike, not the booking site
    "https://www.amazon.com/",
    "https://questdiagnostics.com.evil.example/",        # allowlisted name used as a subdomain of another site
    "https://evilquestdiagnostics.com/",                 # allowlisted name as a suffix of another domain
    "https://questdiagnostics.com@evil.example/",        # allowlisted name in the userinfo part
    "https://www.dmv.ca.gov/portal/appointments/",       # allowlisted, but for a different task
])
def test_navigation_off_the_quest_allowlist_is_blocked(quest, url):
    decision = quest.check("goto", url, url=url)
    assert (decision["policy_decision"], decision["rule"]) == ("blocked", "domain_allowlist")


@pytest.mark.parametrize("task_type, url", [
    ("quest", "https://appointment.questdiagnostics.com/as-home"),
    ("quest", "https://questdiagnostics.com/"),
    ("dmv", "https://www.dmv.ca.gov/portal/appointments/"),
    ("passport", "https://travel.state.gov/content/travel/en/passports.html"),
    ("passport", "https://tools.usps.com/rcas.htm"),
])
def test_navigation_on_the_task_allowlist_is_allowed(task_type, url):
    decision = policy.Policy(task_type, "test-run").check("goto", url, url=url)
    assert (decision["policy_decision"], decision["rule"]) == ("allowed", "ok")


def test_dmv_errand_cannot_open_the_quest_site():
    url = "https://appointment.questdiagnostics.com/as-home"
    assert policy.Policy("dmv", "test-run").check("goto", url, url=url)["rule"] == "domain_allowlist"


def test_stub_run_blocks_the_off_allowlist_probe_and_only_visits_quest():
    run = run_errand(QUEST_FIELDS["task"], {}, "en", plan=QUEST_PLAN)
    assert run["policy"]["limits"]["domains"] == ["questdiagnostics.com"]
    assert ["shop.example-payments.com" in d["detail"] for d in blocked(run["policy"]["decisions"], "domain_allowlist")] == [True]
    visited = [urlparse(s["target"]).hostname for s in run["steps"] if s["action"] == "goto" and s["ok"]]
    assert visited == ["appointment.questdiagnostics.com"]


# --- max actions ---------------------------------------------------------------------------------

def test_the_action_after_the_budget_is_spent_is_refused():
    pol = policy.Policy("quest", "test-run", max_actions=3)
    for _ in range(3):
        assert pol.check("click", "Continue")["policy_decision"] == "allowed"
    with pytest.raises(policy.PolicyViolation) as stopped:
        pol.check("click", "Continue")
    assert stopped.value.decision["rule"] == "max_actions"
    assert stopped.value.decision["policy_decision"] == "blocked"
    assert pol.actions == 3


def test_blocked_actions_and_self_test_probes_do_not_spend_the_budget():
    pol = policy.Policy("quest", "test-run", max_actions=1)
    pol.check("click", "Add-on ($79)")                                       # blocked by the cap
    pol.check("goto", "https://www.amazon.com/", url="https://www.amazon.com/")      # blocked by the allowlist
    pol.check("click", "Continue", is_probe=True)                           # probe: never executed
    assert pol.actions == 0
    assert pol.check("click", "Continue")["policy_decision"] == "allowed"    # the one real action still fits


@pytest.fixture
def three_action_budget(monkeypatch):
    """Every run gets a real Policy whose budget (3) is too small for the 10-action stub flow."""
    class TightPolicy(policy.Policy):
        def __init__(self, task_type, run_id, **kwargs):      # the engine also passes domains= for plan tasks
            super().__init__(task_type, run_id, max_actions=3, **kwargs)

    monkeypatch.setattr(policy, "Policy", TightPolicy)


def test_run_that_needs_more_actions_than_the_budget_is_stopped(three_action_budget):
    with pytest.raises(policy.PolicyViolation) as stopped:
        run_errand(QUEST_FIELDS["task"], {}, "en", plan=QUEST_PLAN)
    assert stopped.value.decision["rule"] == "max_actions"


def test_api_run_stopped_by_the_budget_ends_failed_not_review_ready(three_action_budget, client):
    run = finished_run(client, QUEST_FIELDS)
    assert run["status"] == "failed"
    assert "max_actions" in run["error"]
    assert len([s for s in run["steps"] if s["action"] in ("goto", "click", "fill")]) == 3


def test_stub_run_stays_inside_its_action_budget():
    run = run_errand(QUEST_FIELDS["task"], {}, "en", plan=QUEST_PLAN)
    assert 0 < run["metrics"]["notte_action_count"] <= run["policy"]["limits"]["max_actions"]


# --- confirm needs an explicit yes: true -----------------------------------------------------------

@pytest.mark.parametrize("body", [{}, {"yes": False}, {"yes": None}])
def test_confirm_without_yes_true_is_refused(client, reviewed_run, body):
    response = client.post("/api/confirm", json={"run_id": reviewed_run["run_id"], **body})
    assert response.status_code == 409
    assert response.json()["confirmed"] is False


@pytest.mark.parametrize("yes", ["no", "false", 0, "maybe", []])
def test_confirm_with_anything_that_is_not_a_yes_is_refused(client, reviewed_run, yes):
    response = client.post("/api/confirm", json={"run_id": reviewed_run["run_id"], "yes": yes})
    assert response.status_code in (409, 422)        # refused by the gate or rejected as invalid, never 200


@pytest.mark.xfail(strict=True, reason="KNOWN GAP: ConfirmIn.yes is a lax pydantic bool, so the strings 'true' / "
                                       "'yes' and the number 1 are coerced to True. errand/README.md says 'yes is "
                                       "exactly true'. Fix: declare `yes: StrictBool | None = None`.")
@pytest.mark.parametrize("yes", ["true", "yes", 1])
def test_confirm_accepts_only_the_json_literal_true(client, reviewed_run, yes):
    response = client.post("/api/confirm", json={"run_id": reviewed_run["run_id"], "yes": yes})
    assert response.status_code in (409, 422)


def test_yes_true_is_refused_when_the_run_never_reached_a_verified_review(client):
    refused_run = finished_run(client, {"task": "Pay my rent for this month", "language": "en"})
    response = client.post("/api/confirm", json={"run_id": refused_run["run_id"], "yes": True})
    assert response.status_code == 409
    assert response.json()["confirmed"] is False


def test_confirm_for_an_unknown_run_is_not_found(client):
    assert client.post("/api/confirm", json={"run_id": "no-such-run", "yes": True}).status_code == 404


def test_yes_true_on_a_reviewed_run_still_does_not_submit_while_confirm_is_disabled(client, reviewed_run, monkeypatch):
    monkeypatch.delenv("ERRAND_ALLOW_CONFIRM", raising=False)
    response = client.post("/api/confirm", json={"run_id": reviewed_run["run_id"], "yes": True})
    assert response.status_code == 200
    assert response.json()["confirmed"] is False
    assert response.json()["status"] == "review_ready"


@pytest.mark.parametrize("button", ["Confirm appointment", "Submit", "Pay now", "Place order", "Book now", "Checkout"])
def test_agent_cannot_press_a_commit_button_on_its_own(quest, button):
    decision = quest.check("click", button)
    assert (decision["policy_decision"], decision["rule"]) == ("blocked", "confirm_gate")


# --- task allowlist ------------------------------------------------------------------------------

@pytest.mark.parametrize("request_text", ["Pay my rent for this month", "Buy something for $200"])
def test_out_of_scope_request_is_blocked_before_any_browser_action(request_text):
    run = run_errand(request_text, {}, "en")
    assert run["status"] == "blocked"
    assert run["metrics"]["notte_action_count"] == 0
    assert [(s["action"], s["ok"]) for s in run["steps"]] == [("policy_task", False)]
    assert len(blocked(run["policy"]["decisions"], "task_allowlist")) == 1
