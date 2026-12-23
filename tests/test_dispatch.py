import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path

import dispatch

CONFIG = {
    "pools": {
        "linux": {
            "kind": "docker",
            "labels": ["self-hosted", "linux", "ephemeral"],
            "repos": ["owner/Dotfiles", "owner/app"],
            "max_runners": 3,
        },
        "windows": {
            "kind": "windows",
            "host": "windows",
            "runner_dir": "C:\\Users\\user\\actions-runner\\",
            "labels": ["self-hosted", "windows", "X64"],
            "repos": ["owner/app", "owner/cad"],
        },
        "mac": {
            "kind": "host",
            "runner_dir": "/Users/user/actions-runner/",
            "labels": ["self-hosted", "macOS"],
            "repos": ["owner/ios"],
        },
    }
}

WRAPPER = Path(dispatch.SCRIPT_DIR, "pools", "host", "run-jit.sh")


def config(host_windows=False, **overrides):
    data = {"pools": {name: dict(table) for name, table in CONFIG["pools"].items()}}
    for pool, table in overrides.items():
        data["pools"][pool].update(table)
    return dispatch.parse_config(data, "ARM64", host_windows)


def runner(pool, repo, *, assigned=False, started_at=0.0):
    return dispatch.Runner(name="r", pool=pool, repo=repo, runner_id=1, started_at=started_at, assigned=assigned)


class RepoGuardTest(unittest.TestCase):
    def test_only_private_repositories_get_runners(self):
        self.assertTrue(dispatch.allows_self_hosted({"private": True, "visibility": "private"}))
        self.assertFalse(dispatch.allows_self_hosted({"private": False, "visibility": "public"}))
        self.assertFalse(dispatch.allows_self_hosted({"private": True, "visibility": "internal"}))
        self.assertFalse(dispatch.allows_self_hosted({}))


class ParseConfigTest(unittest.TestCase):
    def test_docker_pool_gets_host_arch_label_and_repos_are_lowercased(self):
        linux, windows, mac = config().pools
        self.assertEqual(linux.labels, ("self-hosted", "linux", "ephemeral", "ARM64"))
        self.assertEqual(linux.repos, {"owner/dotfiles", "owner/app"})
        self.assertEqual(windows.labels, ("self-hosted", "windows", "X64"))
        self.assertEqual(windows.runner_dir, "C:\\Users\\user\\actions-runner")
        self.assertEqual(mac.labels, ("self-hosted", "macOS", "ARM64"))
        self.assertEqual((mac.max_runners, mac.runner_dir), (1, "/Users/user/actions-runner"))

    def test_host_pool_takes_the_path_form_of_the_host_os(self):
        windows_host = {"runner_dir": "C:\\actions-runner\\", "labels": ["self-hosted", "windows", "X64"]}
        mac = config(host_windows=True, mac=windows_host).pools[2]
        self.assertEqual(
            (mac.runner_dir, mac.labels), ("C:\\actions-runner", ("self-hosted", "windows", "X64", "ARM64"))
        )
        with self.assertRaises(dispatch.ConfigError):
            config(host_windows=True)
        with self.assertRaises(dispatch.ConfigError):
            config(mac=windows_host)
        # Stripped to "C:", a drive root would no longer read as a Windows path
        for root in ("C:\\", "C:\\actions-runner\\.."):
            with self.subTest(root), self.assertRaises(dispatch.ConfigError):
                config(host_windows=True, mac={"runner_dir": root})
        with self.assertRaises(dispatch.ConfigError):
            config(mac={"runner_dir": "/opt/.."})

    def test_two_host_pools_cannot_share_or_nest_a_runner_dir(self):
        def with_second_host_pool(runner_dir, first="/Users/user/actions-runner/", host_windows=False):
            first_pool = {**CONFIG["pools"]["mac"], "runner_dir": first}
            second = {**CONFIG["pools"]["mac"], "runner_dir": runner_dir, "labels": ["xcode"]}
            return dispatch.parse_config({"pools": {"mac": first_pool, "xcode": second}}, "ARM64", host_windows)

        overlapping = {
            "same": "/Users/user/actions-runner",
            "dot segment": "/Users/user/./actions-runner",
            "case only": "/Users/user/Actions-Runner",
            "inside": "/Users/user/actions-runner/xcode",
            "outside": "/Users/user",
        }
        for label, runner_dir in overlapping.items():
            with self.subTest(label), self.assertRaises(dispatch.ConfigError):
                with_second_host_pool(runner_dir)
        for runner_dir in ("c:\\actions-runner", "C:\\Actions-Runner\\.\\xcode"):
            with self.subTest(runner_dir), self.assertRaises(dispatch.ConfigError):
                with_second_host_pool(runner_dir, first="C:\\actions-runner", host_windows=True)
        self.assertEqual(len(with_second_host_pool("/Users/user/actions-runner2").pools), 2)

    def test_rejects_unsafe_or_unsupported_settings(self):
        cases = {
            "windows pool with two runners": {"windows": {"max_runners": 2}},
            "quote in runner_dir": {"windows": {"runner_dir": 'C:\\x" & calc'}},
            "space in runner_dir": {"windows": {"runner_dir": "C:\\Users\\First Last\\actions-runner"}},
            "percent in runner_dir": {"windows": {"runner_dir": "C:\\runner-%TEMP%"}},
            "relative runner_dir": {"windows": {"runner_dir": "actions-runner"}},
            "host pool with two runners": {"mac": {"max_runners": 2}},
            "host pool with an ssh host": {"mac": {"host": "mac"}},
            "relative host runner_dir": {"mac": {"runner_dir": "actions-runner"}},
            "backslash in host runner_dir": {"mac": {"runner_dir": "/Users/user/a\\b"}},
            "space in host runner_dir": {"mac": {"runner_dir": "/Users/user/actions runner"}},
            "typo in key": {"linux": {"max_runner": 2}},
            "bad repo": {"linux": {"repos": ["not-a-repo"]}},
        }
        for label, overrides in cases.items():
            with self.subTest(label), self.assertRaises(dispatch.ConfigError):
                config(**overrides)


class MatchPoolTest(unittest.TestCase):
    def setUp(self):
        self.pools = config().pools

    def test_job_needs_every_label_and_a_listed_repo(self):
        linux, windows, mac = self.pools
        self.assertIs(dispatch.match_pool(self.pools, "owner/cad", ["self-hosted", "Windows"]), windows)
        self.assertIs(dispatch.match_pool(self.pools, "owner/ios", ["self-hosted", "macOS", "arm64"]), mac)
        self.assertIsNone(dispatch.match_pool(self.pools, "owner/app", ["self-hosted", "macOS"]))
        self.assertIsNone(dispatch.match_pool(self.pools, "owner/cad", ["self-hosted", "linux"]))
        self.assertIsNone(dispatch.match_pool(self.pools, "owner/cad", ["windows-latest"]))
        # A bare "self-hosted" job from a repo outside the windows pool never reaches the Windows machine
        self.assertIs(dispatch.match_pool(self.pools, "owner/dotfiles", ["self-hosted"]), linux)

    def test_first_pool_in_file_order_wins(self):
        linux = self.pools[0]
        self.assertIs(dispatch.match_pool(self.pools, "owner/app", ["self-hosted"]), linux)


class PlanSpawnsTest(unittest.TestCase):
    def setUp(self):
        self.pools = config().pools
        self.linux, self.windows, _ = self.pools

    def test_windows_pool_runs_one_job_at_a_time_across_repos(self):
        demand = Counter({("windows", "owner/app"): 2, ("windows", "owner/cad"): 1})
        self.assertEqual(dispatch.plan_spawns(self.pools, demand, [], set()), [(self.windows, "owner/app")])
        busy = [runner(self.windows, "owner/app", assigned=True)]
        self.assertEqual(dispatch.plan_spawns(self.pools, demand, busy, set()), [])

    def test_waiting_runners_cover_demand_and_cap_limits_the_rest(self):
        demand = Counter({("linux", "owner/app"): 5})
        waiting = [runner(self.linux, "owner/app")]
        self.assertEqual(dispatch.plan_spawns(self.pools, demand, waiting, set()), [(self.linux, "owner/app")] * 2)

    def test_blocked_pool_is_skipped(self):
        demand = Counter({("linux", "owner/app"): 1})
        self.assertEqual(dispatch.plan_spawns(self.pools, demand, [], {"linux"}), [])


class IdleRunnersTest(unittest.TestCase):
    def test_only_runners_without_a_job_time_out(self):
        linux = config().pools[0]
        old_waiting = runner(linux, "owner/app", started_at=0)
        old_busy = runner(linux, "owner/app", assigned=True, started_at=0)
        new_waiting = runner(linux, "owner/app", started_at=500)
        idle = dispatch.idle_runners([old_waiting, old_busy, new_waiting], now=700, idle_timeout=600)
        self.assertEqual(idle, [old_waiting])


class HostLauncherTest(unittest.TestCase):
    def test_runs_the_wrapper_copied_into_runner_dir(self):
        mac = config().pools[2]
        launcher = dispatch.HostLauncher(mac)
        wrapper = "/Users/user/actions-runner/spawner-run-jit.sh"
        self.assertEqual(launcher.command("r", "owner/ios"), ["/bin/bash", wrapper, "--runner-dir", mac.runner_dir])
        self.assertEqual(launcher._wrapper("--stop")[-1], "--stop")

    def test_windows_host_runs_the_powershell_wrapper_locally(self):
        windows_host = {"runner_dir": "C:\\actions-runner", "labels": ["self-hosted", "windows"]}
        launcher = dispatch.HostLauncher(config(host_windows=True, mac=windows_host).pools[2])
        command = launcher.command("r", "owner/ios")
        self.assertEqual(command[0], "powershell")
        self.assertEqual(
            command[-4:], ["-File", "C:\\actions-runner\\spawner-run-jit.ps1", "-RunnerDir", "C:\\actions-runner"]
        )


class ReapExitedTest(unittest.TestCase):
    def run_to_exit(self, output):
        class FakeGitHub:
            def request(self, method, path, body=None):
                if method == "POST":
                    return {"runner": {"id": 1}, "encoded_jit_config": "jit"}
                raise dispatch.ApiError(404, method, path, "Not Found")

        dispatcher = dispatch.Dispatcher(config(), FakeGitHub(), "owner")
        linux = dispatcher.config.pools[0]
        dispatcher.launchers["linux"].command = lambda name, repo: [sys.executable, "-c", f"print({output!r})"]
        dispatcher.spawn(linux, "owner/app")
        dispatcher.runners[0].proc.wait(timeout=10)
        dispatcher.reap_exited()
        self.assertEqual(dispatcher.runners, [])
        return dispatcher.blocked_until

    def test_only_a_runner_that_never_took_a_job_pauses_the_pool(self):
        # The job started and ended between two scans, so GitHub's job list never showed it as assigned
        self.assertEqual(self.run_to_exit("2026-01-01 00:00:00Z: Running job: lint"), {})
        self.assertIn("linux", self.run_to_exit("docker: Error response from daemon: input/output error"))


class StartProcessTest(unittest.TestCase):
    def test_jit_config_reaches_the_runner_on_stdin_and_never_in_its_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            received = Path(tmp, "stdin")
            copy_stdin = "import sys; open(sys.argv[1], 'w').write(sys.stdin.read())"
            proc = dispatch.start_process([sys.executable, "-c", copy_stdin, str(received)], "jit-secret")
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(received.read_text(), "jit-secret\n")
        self.assertNotIn("jit-secret", " ".join(proc.args))


@unittest.skipIf(os.name == "nt", "the POSIX wrapper")
class HostWrapperTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runner_dir = Path(tmp.name).resolve()

    def wrapper(self, *args, stdin=""):
        return subprocess.run(
            ["/bin/bash", str(WRAPPER), "--runner-dir", str(self.runner_dir), *args],
            check=False,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_runs_the_runner_with_the_config_in_its_environment_and_cleans_up(self):
        (self.runner_dir / "_work").mkdir()
        (self.runner_dir / "_work" / "stale").touch()
        (self.runner_dir / ".runner").touch()
        run_sh = self.runner_dir / "run.sh"
        run_sh.write_text(
            "#!/bin/bash\n"
            '[ ! -e "$(dirname "$0")/_work" ] && [ ! -e "$(dirname "$0")/.runner" ] || exit 1\n'
            '[ "$ACTIONS_RUNNER_INPUT_JITCONFIG" = jit-secret ] || exit 1\n'
            'mkdir "$(dirname "$0")/_work"\n'
            "exit 7\n"
        )
        run_sh.chmod(0o755)
        result = self.wrapper(stdin="jit-secret\n")
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertFalse((self.runner_dir / "_work").exists())
        self.assertNotIn("jit-secret", result.stdout + result.stderr)

    def test_stop_kills_leftover_runner_processes_and_their_children(self):
        listener = self.runner_dir / "bin" / "Runner.Listener"
        listener.parent.mkdir()
        listener.write_text('sleep 60 &\necho $! > "$(dirname "$0")/child.pid"\nwait\n')
        # Started the way the runner starts a run: step, whose option arguments come before the script
        leftover = subprocess.Popen(
            ["/bin/bash", "--noprofile", "--norc", "-eo", "pipefail", str(listener)], start_new_session=True
        )
        self.addCleanup(leftover.kill)
        child_pid_file = self.runner_dir / "bin" / "child.pid"
        deadline = time.monotonic() + 10
        while not child_pid_file.exists() or not child_pid_file.read_text().strip():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.1)
        child_pid = int(child_pid_file.read_text())
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        reader_script = Path(outside.name, "read-log.sh")
        reader_script.write_text('tail -f "$1"\n')

        def kill_group(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        # bash -s waits for commands on the open stdin pipe
        log_readers = [
            subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True)
            for command in (
                ["tail", "-f", str(child_pid_file)],
                ["/bin/bash", "-c", f"tail -f {child_pid_file}; true"],
                ["/bin/bash", str(reader_script), str(child_pid_file)],
                ["/bin/bash", "-s", str(child_pid_file)],
            )
        ]
        for log_reader in log_readers:
            self.addCleanup(log_reader.stdin.close)
            self.addCleanup(log_reader.wait)
            # The bash readers start tail as a child, which would outlive a kill of bash alone
            self.addCleanup(kill_group, log_reader.pid)

        result = self.wrapper("--stop")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(leftover.wait(timeout=10), -9)
        self.assertEqual([reader.poll() for reader in log_readers], [None] * len(log_readers))
        while True:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            self.assertLess(time.monotonic(), deadline + 10)
            time.sleep(0.1)


if __name__ == "__main__":
    unittest.main()
