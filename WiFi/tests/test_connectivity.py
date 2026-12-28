"""模拟 curl 和单调时钟，验证不同地区与协议的探测互不干扰。"""

import unittest
from unittest.mock import Mock, patch

import connectivity as c


def response(code=204, body=b"", exit_code=0):
    process = Mock(returncode=exit_code)
    process.poll.return_value = exit_code
    process.communicate.return_value = body + c.STATUS_MARKER + str(code).encode("ascii"), None
    return process


def pending():
    process = Mock()
    process.poll.return_value = None
    return process


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        timer = patch.object(c, "time")
        clock = timer.start()
        self.addCleanup(timer.stop)
        clock.monotonic.side_effect = lambda: self.now
        clock.sleep.side_effect = self.advance

    def advance(self, seconds):
        self.now += seconds

    def probe(self, versions, jobs):
        self.now = 0.0
        self.starts = {}

        def start(probe, region, version, deadline):
            key = (probe.name, version)
            self.assertNotIn(key, self.starts)
            self.assertEqual(deadline, 3.0)
            self.starts[key] = self.now
            return jobs[key]

        with patch.object(c, "start_probe", side_effect=start):
            return c.probe_internet(versions)

    def test_only_available_versions_and_skip_backups_on_success(self):
        for versions in [(), (4,), (6,), (4, 6)]:
            with self.subTest(versions=versions):
                jobs = {(name, v): response() for name in ("Huawei", "YouTube") for v in versions}
                results = self.probe(versions, jobs)
                self.assertEqual(set(self.starts), set(jobs))
                self.assertEqual(set(results), {(r, v) for r in ("国内", "国外") for v in versions})
                for v in versions:
                    for region, name in (("国内", "Huawei"), ("国外", "YouTube")):
                        result = results[region, v]
                        self.assertTrue(result.ok)
                        self.assertEqual(result.detail, name)

    def test_domestic_recheck_only_runs_domestic_primaries_and_backups(self):
        with patch.object(c, "start_probe", side_effect=lambda *args: response(exit_code=28)) as start:
            results = c.probe_internet((4, 6), regions=("国内",))
        self.assertEqual(set(results), {("国内", 4), ("国内", 6)})
        self.assertEqual(
            {(p.name, region, v) for (p, region, v, _), _ in start.call_args_list},
            {(p.name, "国内", v) for v in (4, 6) for p in c.PROBES["国内", v]},
        )
        self.assertTrue(all(result.attempted and not result.ok for result in results.values()))

    def test_unstarted_group_is_distinct_from_a_network_failure(self):
        def start(probe, region, version, deadline):
            return response(exit_code=7) if version == 6 and probe == c.VIVO else None

        with patch.object(c, "start_probe", side_effect=start):
            results = c.probe_internet((4, 6), regions=("国内",))
        self.assertFalse(results["国内", 4].attempted)
        self.assertTrue(results["国内", 6].attempted)
        self.assertFalse(any(result.ok for result in results.values()))

    def test_primaries_finishing_at_400_ms_skip_all_backups(self):
        jobs = {(name, v): response() for name in ("Huawei", "YouTube") for v in (4, 6)}
        for job in jobs.values():
            job.poll.side_effect = lambda: 0 if self.now >= 0.4 else None
        results = self.probe((4, 6), jobs)
        self.assertEqual(set(self.starts), set(jobs))
        self.assertEqual(len(results), 4)
        for result in results.values():
            self.assertTrue(result.ok)
            self.assertAlmostEqual(result.elapsed, 0.4, delta=0.01)

    def test_backup_wins_without_stopping_another_group(self):
        delayed = response()
        delayed.poll.side_effect = lambda: 0 if self.now >= 0.7 else None
        jobs = {
            ("Huawei", 4): pending(), ("Xiaomi", 4): response(), ("vivo", 4): pending(),
            ("YouTube", 4): pending(), ("Google", 4): delayed,
        }
        results = self.probe((4,), jobs)
        domestic, abroad = results["国内", 4], results["国外", 4]
        self.assertEqual((domestic.detail, abroad.detail), ("Xiaomi", "Google"))
        self.assertAlmostEqual(self.starts["Xiaomi", 4], 0.5, delta=0.01)
        self.assertLess(domestic.elapsed, abroad.elapsed)
        delayed.kill.assert_not_called()
        for name in ("Huawei", "vivo", "YouTube"):
            jobs[name, 4].kill.assert_called_once()
            jobs[name, 4].communicate.assert_called_once()

    def test_each_group_waits_from_its_own_start(self):
        starts = {}

        def start(probe, region, version, deadline):
            starts[probe.name] = self.now
            self.assertEqual(deadline, 3.0)
            if probe.name == "Huawei":
                self.advance(0.08)
                return response()
            return pending() if probe.name == "YouTube" else response()

        with patch.object(c, "start_probe", side_effect=start):
            results = c.probe_internet((4,))
        self.assertEqual(results["国外", 4].detail, "Google")
        self.assertAlmostEqual(starts["Google"] - starts["YouTube"], 0.5, delta=0.01)

    def test_reject_portals_and_report_group_failures(self):
        results = self.probe((4,), {
            ("Huawei", 4): response(302), ("Xiaomi", 4): response(exit_code=6),
            ("vivo", 4): response(200, b"login"), ("YouTube", 4): response(302),
            ("Google", 4): response(204, b"login"),
        })
        self.assertFalse(results["国内", 4].ok)
        self.assertFalse(results["国外", 4].ok)
        for detail in ("Huawei HTTP 302", "Xiaomi DNS", "vivo HTTP 200"):
            self.assertIn(detail, results["国内", 4].detail)
        self.assertIn("YouTube HTTP 302", results["国外", 4].detail)
        self.assertIn("Google 正文不符", results["国外", 4].detail)

    def test_hung_probes_share_deadline_and_are_cleaned_up(self):
        names = ("Huawei", "Xiaomi", "vivo", "YouTube", "Google")
        jobs = {(n, v): pending() for n in names for v in (4, 6) if (n, v) != ("Xiaomi", 6)}
        results = self.probe((4, 6), jobs)
        self.assertEqual(self.now, 3.0)
        self.assertEqual(set(self.starts), set(jobs))
        for (name, version), started in self.starts.items():
            with self.subTest(name=name, version=version):
                if name in ("Huawei", "YouTube"):
                    self.assertEqual(started, 0.0)
                else:
                    self.assertGreaterEqual(started, 0.5)
                    self.assertLessEqual(started, 0.51)
        for group, count in {("国内", 4): 3, ("国内", 6): 2, ("国外", 4): 2, ("国外", 6): 2}.items():
            result = results[group]
            self.assertFalse(result.ok)
            self.assertEqual(result.detail.count("超时"), count)
            self.assertEqual(result.elapsed, 3.0)
        for job in jobs.values():
            job.kill.assert_called_once()
            job.communicate.assert_called_once()

    def test_immediate_failure_starts_backups_without_waiting(self):
        for version, failed in ((4, response(exit_code=7)), (6, None)):
            with self.subTest(version=version):
                results = self.probe((version,), {
                    ("Huawei", version): response(), ("YouTube", version): failed,
                    ("Google", version): response(),
                })
                self.assertTrue(results["国外", version].ok)
                self.assertEqual(results["国外", version].detail, "Google")
                self.assertEqual(self.starts["Google", version], 0.0)

    def test_foreign_endpoints_match_for_both_versions(self):
        for version in (4, 6):
            self.assertEqual(c.PROBES["国外", version], (
                c.Probe("YouTube", "https://www.youtube.com/generate_204", 204, b""),
                c.Probe("Google", "https://www.google.com/generate_204", 204, b""),
            ))

    @patch.object(c.subprocess, "Popen")
    def test_curl_ip_family_and_domestic_proxy_bypass(self, popen):
        for (region, version), probes in c.PROBES.items():
            for probe in probes:
                with self.subTest(region=region, version=version, name=probe.name):
                    c.start_probe(probe, region, version, deadline=3.0)
                    args = popen.call_args.args[0]
                    self.assertTrue(f"-{version}" in args or f"--ipv{version}" in args)
                    self.assertTrue(any(arg.startswith(probe.url + "?") for arg in args))
                    if region == "国内":
                        self.assertEqual(args[args.index("--noproxy") + 1], "*")
                    else:
                        self.assertNotIn("--noproxy", args)


if __name__ == "__main__":
    unittest.main()
