import base64
import unittest
import urllib.error
from unittest.mock import Mock, patch
import native_updates as updates

def run(run_id, sha=None, branch="mac-app-beta", conclusion="success", repository=updates.REPO):
    return {"id":run_id, "head_sha":sha or ("%040x" % run_id),
            "head_branch":branch, "status":"completed", "conclusion":conclusion,
            "head_repository":{"full_name":repository}}

def artifact(artifact_id, arch="x86_64", expired=False):
    return {"name":"PiVault-Mac-beta-" + arch, "id":artifact_id, "expired":expired}

def source(version):
    return {"encoding":"base64", "content":base64.b64encode(f'VERSION = "{version}"\n'.encode()).decode()}

class UpdatesTests(unittest.TestCase):
    def fetcher(self, runs, data):
        def fetch(path):
            if path.startswith("/actions/workflows/"):
                return {"workflow_runs":runs}
            if "/artifacts" in path:
                run_id = int(path.split("/")[3])
                return {"artifacts":data[run_id][0]}
            if "/contents/native_backend.py?ref=" in path:
                return source(data[int(path.split("=")[1],16)][1])
            self.fail("Unexpected API path: "+path)
        return Mock(side_effect=fetch)

    def test_numeric_beta_order(self):
        self.assertGreater(updates.version_key("2.0.0-beta.10"), updates.version_key("2.0.0-beta.4"))
        self.assertGreater(updates.version_key("2.0.0"), updates.version_key("2.0.0-beta.10"))
        with self.assertRaises(ValueError):
            updates.version_key("not-a-version")

    def test_download_latest_success_not_an_older_rebuild(self):
        fetch = self.fetcher([run(12),run(11),run(10)],
                             {12:([artifact(100)],"2.0.0-beta.3"),
                              11:([artifact(99)],"2.0.0-beta.10"),
                              10:([artifact(98)],"2.0.0-beta.4")})
        result = updates.check(fetch, "x86_64", "2.0.0-beta.4")
        self.assertTrue(result["available"])
        self.assertEqual(result["latest"], "2.0.0-beta.10")
        self.assertEqual(result["download_url"], updates.WEB+"/actions/runs/11/artifacts/99")

    def test_wrong_arch_expired_failed_and_fork_are_skipped(self):
        runs = [run(10, conclusion="failure"), run(9, repository="other/PiVault"),
                run(8, branch="main"), run(7),run(6)]
        fetch = self.fetcher(runs, {7:([artifact(71, "arm64"), artifact(72, expired=True)],"2.0.0-beta.9"),
                                    6:([artifact(61)],"2.0.0-beta.4")})
        result=updates.check(fetch, "x86_64", "2.0.0-beta.4")
        self.assertFalse(result["available"])
        self.assertEqual(result["latest"], "2.0.0-beta.4")
        self.assertEqual(result["download_url"], updates.WEB+"/actions/runs/6/artifacts/61")

    def test_beta8_update_skips_unavailable_rewritten_commits(self):
        base = self.fetcher([run(8), run(7), run(6)],
                            {8:([artifact(80)],"2.0.0-beta.8"),
                             7:([artifact(70)],"2.0.0-beta.7"),
                             6:([artifact(60)],"2.0.0-beta.6")})
        def fetch(path):
            if "/contents/native_backend.py?ref=" in path and path.endswith("%040x" % 7):
                raise urllib.error.HTTPError(path, 404, "Old commit gone", {}, None)
            return base(path)
        result = updates.check(fetch, "x86_64", "2.0.0-beta.7")
        self.assertTrue(result["available"])
        self.assertEqual(result["latest"], "2.0.0-beta.8")
        self.assertEqual(result["download_url"], updates.WEB+"/actions/runs/8/artifacts/80")

    def test_no_valid_build_fails_cleanly(self):
        fetch=self.fetcher([run(1)], {1:([artifact(1, expired=True)],"2.0.0-beta.5")})
        with self.assertRaisesRegex(RuntimeError, "No successful"):
            updates.check(fetch,"x86_64")

    def test_malformed_version_never_becomes_downloadable(self):
        fetch=self.fetcher([run(1)], {1:([artifact(1)],"https://malicious.invalid")})
        with self.assertRaises(RuntimeError):
            updates.check(fetch,"x86_64")

    def test_update_endpoint_rejects_redirects(self):
        self.assertIsNone(updates.NoRedirect().redirect_request(None,None,302,None,None,"https://evil.invalid"))
        with self.assertRaises(ValueError):
            updates.fetch_json("//evil.invalid")
