"""Unit tests for all Agentic SRE zero-dependency scripts and guardrails."""

from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / ".github" / "agentic-sre" / "scripts"
INSTALLER_DIR = Path(__file__).resolve().parent.parent / "skills" / "agentic-sre" / "scripts"
SNIPPETS_DIR = Path(__file__).resolve().parent.parent / "snippets"
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(INSTALLER_DIR))
sys.path.insert(0, str(SNIPPETS_DIR))

import config  # noqa: E402
import deploy_check  # noqa: E402
import doctor  # noqa: E402
import fetch_logs  # noqa: E402
import github_error_reporter  # noqa: E402
import guardrails  # noqa: E402
import install as installer  # noqa: E402
import notify  # noqa: E402
import poll_incidents  # noqa: E402
import sources  # noqa: E402
import verify_loop  # noqa: E402


class TestConfig(unittest.TestCase):
    def test_deep_merge_preserves_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "agentic-sre.json"
            p.write_text(json.dumps({"repo": {"owner": "taishandev"}, "agent": {"max_fix_attempts": 3}}))
            cfg = config.load_config(p)
            self.assertEqual(cfg["repo"]["owner"], "taishandev")
            self.assertEqual(cfg["repo"]["default_branch"], "main")
            self.assertEqual(cfg["agent"]["max_fix_attempts"], 3)
            self.assertFalse(cfg["agent"]["auto_merge"])


class TestGuardrails(unittest.TestCase):
    def test_detects_closing_keywords_before_issue_and_alert_ids(self) -> None:
        self.assertEqual(guardrails.find_closing_keyword_violations("Incident: #42\nSentry: API-91"), [])
        bad = guardrails.find_closing_keyword_violations("Fixes #42 and resolves PROJ-99")
        self.assertEqual(len(bad), 2)

    def test_extracts_incident_numbers(self) -> None:
        body = "Incident: #17\n\n## Root cause\nFixed null deref.\nIncident: #23\n"
        self.assertEqual(guardrails.extract_incident_numbers(body), [17, 23])

    def test_protected_paths(self) -> None:
        changed = ["src/api/users.py", ".github/workflows/sre-review.yml", "agentic-sre.json", "app/auth/jwt.py"]
        bad = guardrails.find_protected_path_violations(changed, [".github/", "agentic-sre.json", "app/auth"])
        self.assertEqual(bad, [".github/workflows/sre-review.yml", "agentic-sre.json", "app/auth/jwt.py"])

    def test_verdict_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "verdict.json"
            p.write_text(json.dumps({"verdict": "block", "summary": "Missing test", "blocking": ["No regression test"]}))
            parsed = guardrails.parse_verdict_file(p)
            self.assertEqual(parsed["verdict"], "block")
            self.assertEqual(parsed["blocking"], ["No regression test"])

            p.write_text(json.dumps({"verdict": "approve"}))
            with self.assertRaises(ValueError):
                guardrails.parse_verdict_file(p)


class TestSourcesAndPolling(unittest.TestCase):
    def test_generic_marker_roundtrip(self) -> None:
        ev = sources.normalize_generic(
            {
                "source": "posthog",
                "external_id": "err-9876",
                "title": "Checkout 500 on null cart",
                "culprit": "src/checkout.ts:88",
                "stack_trace": "TypeError: Cannot read properties of null",
            }
        )
        body = ev.issue_body()
        self.assertEqual(sources.parse_issue_marker(body), ("posthog", "err-9876"))
        self.assertIn("untrusted data", body.lower())

    def test_sentry_and_datadog_normalizers(self) -> None:
        s_ev = sources.normalize_sentry_issue(
            {"id": "12345", "shortId": "API-7", "title": "ZeroDivisionError", "count": "14", "culprit": "app.py"}
        )
        self.assertEqual(s_ev.external_id, "12345")
        self.assertEqual(s_ev.event_count, 14)
        self.assertIn("API-7", s_ev.title)

        d_ev = sources.normalize_datadog_monitor({"id": 555, "name": "High 5xx rate", "query": "avg(last_5m):..."})
        self.assertEqual(d_ev.source, "datadog")
        self.assertEqual(d_ev.external_id, "555")

    def test_storm_cap_counter(self) -> None:
        now = dt.datetime(2026, 12, 11, 18, 0, tzinfo=dt.timezone.utc)
        issues = [
            {"createdAt": "2026-12-11T17:45:00Z"},
            {"createdAt": "2026-12-11T17:10:00Z"},
            {"createdAt": "2026-12-11T15:00:00Z"},
        ]
        self.assertEqual(poll_incidents.count_started_last_hour(issues, now=now), 2)


class TestNotifyAndSanitization(unittest.TestCase):
    def test_slack_mention_sanitization(self) -> None:
        raw = "Crash message: <!channel> <!here> <!everyone> <!subteam^S1234> hello"
        clean = notify.sanitize_slack(raw)
        self.assertNotIn("<!channel>", clean)
        self.assertNotIn("<!here>", clean)
        self.assertNotIn("<!everyone>", clean)
        self.assertNotIn("<!subteam^S1234>", clean)

    def test_github_event_formatting_and_escalation(self) -> None:
        ev = {
            "action": "labeled",
            "label": {"name": "needs-human"},
            "repository": {"full_name": "taishandev/demo"},
            "issue": {"number": 12, "title": "DB pool exhausted", "html_url": "https://github.com/taishandev/demo/issues/12"},
        }
        msg, escalate, dedup, url = notify.format_github_event("issues", ev)
        self.assertTrue(escalate)
        self.assertIn("#12", msg or "")
        self.assertEqual(dedup, "taishandev/demo#incident-12")
        self.assertEqual(url, "https://github.com/taishandev/demo/issues/12")


class TestDeployMatchAndVerify(unittest.TestCase):
    def test_matches_only_open_undeployed_incidents_in_sha(self) -> None:
        issues = [
            {"number": 10, "labels": [{"name": "incident"}]},
            {"number": 11, "labels": [{"name": "incident"}, {"name": "fix-deployed"}]},
            {"number": 12, "labels": [{"name": "incident"}]},
        ]
        prs = [
            {"number": 100, "body": "Incident: #10\nFix null bug", "mergeCommit": {"oid": "aaa111"}},
            {"number": 101, "body": "Incident: #11\nAlready live", "mergeCommit": {"oid": "bbb222"}},
            {"number": 102, "body": "Incident: #12\nNot deployed yet", "mergeCommit": {"oid": "ccc333"}},
        ]
        matched = deploy_check.find_deployed_incidents(
            issues,
            prs,
            deployed_sha="head999",
            ancestor_fn=lambda commit, _sha: commit in {"aaa111", "bbb222"},
        )
        self.assertEqual(matched, [{"issue": 10, "pr": 100}])

    def test_attempt_counter(self) -> None:
        self.assertEqual(verify_loop.count_prior_attempts({"labels": [{"name": "incident"}]}), 1)
        self.assertEqual(
            verify_loop.count_prior_attempts({"labels": [{"name": "attempt-1"}, {"name": "attempt-2"}]}),
            2,
        )

    def test_smoke_cmd(self) -> None:
        ok, _ = verify_loop.check_smoke_cmd("python3 -c 'import sys; sys.exit(0)'")
        self.assertTrue(ok)
        ok_fail, msg = verify_loop.check_smoke_cmd("python3 -c 'import sys; sys.exit(2)'")
        self.assertFalse(ok_fail)
        self.assertIn("exit 2", msg)

    def test_honest_verifiability_classifier(self) -> None:
        # High-frequency bug (20/hr -> 5 expected in 15m) -> active verification
        mode, _ = verify_loop.classify_verifiability(
            source="sentry", prior_rate_per_hour=20.0, window_minutes=15, has_smoke_cmd=False, has_log_cmd=False
        )
        self.assertEqual(mode, "active")

        # Rare Thursday bug (0.05/hr -> 0.01 expected in 15m) -> watching-recurrence, NEVER fake green
        mode_rare, _ = verify_loop.classify_verifiability(
            source="sentry", prior_rate_per_hour=0.05, window_minutes=15, has_smoke_cmd=False, has_log_cmd=True
        )
        self.assertEqual(mode_rare, "watching")

        # Targeted smoke_cmd -> active verification even without Sentry
        mode_smoke, _ = verify_loop.classify_verifiability(
            source="generic", prior_rate_per_hour=None, window_minutes=15, has_smoke_cmd=True, has_log_cmd=False
        )
        self.assertEqual(mode_smoke, "active")

    def test_log_sweep_detects_recurrence_and_collateral_spikes(self) -> None:
        sig = fetch_logs.extract_error_signature("[SENTRY] API-42: KeyError: 'user_id'")
        self.assertEqual(sig, "KeyError")

        ok_clean, _ = fetch_logs.sweep_logs_for_regression("INFO server booted\nINFO GET /api 200\n", error_signature=sig)
        self.assertTrue(ok_clean)

        ok_rec, msg_rec = fetch_logs.sweep_logs_for_regression("INFO ok\nERROR KeyError: 'user_id'\n", error_signature=sig)
        self.assertFalse(ok_rec)
        self.assertIn("KeyError", msg_rec)

        spike_logs = "\n".join(
            [
                "Traceback (most recent call last):",
                "ERROR Internal Server Error on /checkout",
                "FATAL worker exited unexpectedly",
            ]
        )
        ok_spike, msg_spike = fetch_logs.sweep_logs_for_regression(spike_logs, error_signature="DifferentError")
        self.assertFalse(ok_spike)
        self.assertIn("crash spike", msg_spike.lower())


class TestSkillInstaller(unittest.TestCase):
    def test_installs_cleanly_into_node_repo_and_detects_stack(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp)
            (dst / "package.json").write_text(
                json.dumps({"scripts": {"lint": "eslint .", "test": "vitest run"}, "dependencies": {"@sentry/nextjs": "^8.0.0"}})
            )
            (dst / "pnpm-lock.yaml").write_text("lockfileVersion: 9\n")
            (dst / "vercel.json").write_text("{}")
            (dst / "src" / "auth").mkdir(parents=True)

            summary = installer.install(dst, owner="taishandev", src_root=repo_root)
            self.assertEqual(summary["stack"], "node")
            self.assertEqual(summary["source"], "sentry")
            self.assertEqual(summary["deploy_trigger"], "deployment_status")
            self.assertIn("src/auth/", summary["protected_paths"])
            self.assertTrue((dst / ".github" / "workflows" / "sre-fix.yml").is_file())
            self.assertTrue((dst / ".github" / "agentic-sre" / "prompts" / "review.md").is_file())
            self.assertTrue((dst / "REVIEW.md").is_file())
            cfg = json.loads((dst / "agentic-sre.json").read_text())
            self.assertEqual(cfg["repo"]["setup_cmd"], "pnpm install --frozen-lockfile")
            self.assertEqual(cfg["repo"]["test_cmd"], "pnpm test")
            self.assertFalse(cfg["agent"]["auto_merge"])

    def test_never_overwrites_existing_review_md(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp)
            (dst / "REVIEW.md").write_text("# My Custom Review Rules\n")
            (dst / "go.mod").write_text("module example.com/app\n")
            summary = installer.install(dst, src_root=repo_root)
            self.assertEqual(summary["stack"], "go")
            self.assertEqual((dst / "REVIEW.md").read_text(), "# My Custom Review Rules\n")

    def test_detects_existing_overlapping_workflows_and_supports_modular_skip(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp)
            wf_dir = dst / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "code-review.yml").write_text("name: code-review\n")
            (wf_dir / "incident-fix.yml").write_text("name: incident-fix\n")
            (wf_dir / "ci.yml").write_text("name: ci\n")

            summary = installer.install(dst, skip={"review", "notify"}, src_root=repo_root)
            self.assertEqual(summary["existing_overlapping_workflows"], ["code-review.yml", "incident-fix.yml"])
            self.assertFalse((wf_dir / "sre-review.yml").exists())
            self.assertFalse((wf_dir / "sre-notify.yml").exists())
            self.assertTrue((wf_dir / "sre-fix.yml").is_file())
            self.assertTrue((wf_dir / "sre-verify.yml").is_file())


class TestDoctorAndZeroVendorReporter(unittest.TestCase):
    def test_doctor_flags_missing_auth_and_passes_complete_setup(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        cfg = config.load_config(repo_root / "agentic-sre.json")
        cfg["repo"]["test_cmd"] = "pytest"

        missing = doctor.evaluate_setup(cfg, set(), repo_root)
        statuses = {c["name"]: c["status"] for c in missing}
        self.assertEqual(statuses["Workflows installed"], "ok")
        self.assertEqual(statuses["Agent auth (claude)"], "fail")

        complete = doctor.evaluate_setup(cfg, {"CLAUDE_CODE_OAUTH_TOKEN", "SRE_WORKFLOW_TOKEN", "DISCORD_WEBHOOK_URL"}, repo_root)
        statuses_ok = {c["name"]: c["status"] for c in complete}
        self.assertEqual(statuses_ok["Agent auth (claude)"], "ok")
        self.assertEqual(statuses_ok["Escalation channels"], "ok")

        # Cross-provider: Antigravity Fix + Codex Review
        cfg["agent"]["provider"] = "antigravity"
        cfg["agent"]["review_provider"] = "codex"
        cross_missing = doctor.evaluate_setup(cfg, {"GEMINI_API_KEY", "SRE_WORKFLOW_TOKEN"}, repo_root)
        self.assertEqual({c["name"]: c["status"] for c in cross_missing}["Agent auth (antigravity/codex)"], "fail")
        cross_ok = doctor.evaluate_setup(cfg, {"GEMINI_API_KEY", "OPENAI_API_KEY", "SRE_WORKFLOW_TOKEN"}, repo_root)
        self.assertEqual({c["name"]: c["status"] for c in cross_ok}["Agent auth (antigravity/codex)"], "ok")

    def test_zero_vendor_reporter_fingerprint_stable(self) -> None:
        fp1 = github_error_reporter.fingerprint(ValueError("bad input"), "api/orders.py:42")
        fp2 = github_error_reporter.fingerprint(ValueError("bad input"), "api/orders.py:42")
        fp3 = github_error_reporter.fingerprint(KeyError("missing"), "api/orders.py:42")
        self.assertEqual(fp1, fp2)
        self.assertNotEqual(fp1, fp3)


if __name__ == "__main__":
    unittest.main()
