"""Fixed test entrypoint. Repository code runs only after workload setup."""
import collections
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
MAX_TESTS = 200
ROOT_PREFIX = os.fspath(ROOT) + os.sep


def verify_isolation(mode):
    # This runs before adding any repository directory to Python's import path.
    fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    required = {"Seccomp": "2", "NoNewPrivs": "1", "CapEff": "0000000000000000"}
    if (os.getpid() != 1 or os.geteuid() != 65534 or os.getegid() != 65534
            or any(fields.get(key, "").strip() != expected for key, expected in required.items())
            or any(interface.name != "lo" for interface in Path("/sys/class/net").iterdir())
            or any(not os.statvfs(path).f_flag & os.ST_RDONLY for path in ("/", "/workspace", "/harness.py"))
            or (mode == "apparmor" and Path("/proc/self/attr/current").read_text().strip() != "docker-default (enforce)")):
        raise SystemExit(78)


class EvidenceResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.outcomes = {}
        self.production_calls = set()

    def trace_call(self, frame, event, arg):
        filename = frame.f_code.co_filename
        if event == "call" and filename.startswith(ROOT_PREFIX) and len(self.production_calls) < 64:
            path = filename[len(ROOT_PREFIX):].replace(os.sep, "/")
            if not path.startswith("tests/"):
                symbol = frame.f_code.co_qualname.replace(".<locals>.", ".")
                self.production_calls.add((path, symbol))
        return None

    def startTest(self, test):
        super().startTest(test)
        self.production_calls.clear()
        self.previous_trace = sys.getprofile()
        sys.setprofile(self.trace_call)

    def stopTest(self, test):
        sys.setprofile(self.previous_trace)
        super().stopTest(test)

    def record(self, test, outcome, err=None):
        frames = []
        exception, category = None, None
        if err:
            exception = err[0].__name__
            tb = err[2]
            while tb:
                filename = Path(tb.tb_frame.f_code.co_filename).resolve()
                if filename.is_relative_to(ROOT):
                    relative = filename.relative_to(ROOT).as_posix()
                    if not relative.startswith("tests/"):
                        frames.append(relative)
                tb = tb.tb_next
            if isinstance(test, unittest.loader._FailedTest):
                category = "collection"
            elif issubclass(err[0], (ImportError, SyntaxError)):
                category = "environment"
            elif issubclass(err[0], AssertionError):
                category = "assertion"
            else:
                category = "production_runtime" if frames else "test_error"
        entry = dict(outcome=outcome, exception=exception, category=category,
                     production_frames=sorted(set(frames))[:8],
                     production_calls=[dict(path=path, symbol=symbol)
                                       for path, symbol in sorted(self.production_calls)] if err else [])
        previous = self.outcomes.get(test.id())
        categories = set((previous or {}).get("failure_categories", []))
        if category:
            categories.add(category)
        entry["failure_categories"] = sorted(categories)
        if previous is None or outcome != "passed":
            self.outcomes[test.id()] = entry

    def addSuccess(self, test):
        super().addSuccess(test)
        self.record(test, "passed")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.record(test, "failed", err)

    def addError(self, test, err):
        super().addError(test, err)
        self.record(test, "error", err)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.record(test, "skipped")

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.record(test, "expected_failure", err)

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.record(test, "unexpected_success")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err:
            self.record(test, "failed" if issubclass(err[0], AssertionError) else "error", err)


def test_ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from test_ids(test)
        else:
            yield test.id()


def prepare_inputs(inputs):
    if not os.statvfs(inputs).f_flag & os.ST_RDONLY:
        raise SystemExit(78)
    plan = json.loads((inputs / "plan.json").read_text(encoding="utf-8"))
    version = ".".join(map(str, sys.version_info[:3]))
    if (not version.startswith(plan["python_minor"] + ".")
            or (plan["requested"].count(".") == 2 and version != plan["requested"])):
        raise SystemExit("The pinned sandbox image runs a different Python version than the repository requires.")
    if plan["requires_python"]:
        subprocess.run([sys.executable, "-I", "-B", "-c",
                        "from pip._vendor.packaging.specifiers import SpecifierSet; import sys; "
                        "sys.exit(0 if sys.argv[2] in SpecifierSet(sys.argv[1]) else 1)",
                        plan["requires_python"], version], check=True)
    if (inputs / "requirements.lock").exists():
        subprocess.run([sys.executable, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check",
                        "--no-cache-dir", "install", "--no-index", "--only-binary=:all:", "--require-hashes",
                        "--ignore-installed", "--no-compile", "--find-links", str(inputs / "w"),
                        "--target", "/packages", "-r", str(inputs / "requirements.lock")], check=True)
        # Adding the directory directly avoids processing .pth files or sitecustomize.
        sys.path.append("/packages")
    return plan, version


def unittest_report():
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_*.py")
    discovered = list(test_ids(suite))
    if len(discovered) > MAX_TESTS:
        raise SystemExit("FixForge supports at most 200 discovered tests per suite")
    result = unittest.TextTestRunner(verbosity=2, resultclass=EvidenceResult).run(suite)
    return dict(report_version=2, tests=result.testsRun, test_ids=discovered, outcomes=result.outcomes,
                failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped),
                expected_failures=len(result.expectedFailures), unexpected_successes=len(result.unexpectedSuccesses),
                import_errors=sum(isinstance(test, unittest.loader._FailedTest) for test, _ in result.errors),
                successful=result.wasSuccessful())


def pytest_report(plan):
    import pytest

    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    regression = "tests/test_fixforge_regression.py"
    test_files = set(plan["test_files"]) | {regression}

    class Evidence:
        collected = []
        import_errors = 0

        def __init__(self):
            self.outcomes = {}
            self.calls = set()

        @staticmethod
        def identity(item):
            if item.nodeid.startswith(regression + "::"):
                return "test_fixforge_regression." + item.nodeid[len(regression) + 2:]
            return item.nodeid

        def trace_call(self, frame, event, arg):
            filename = frame.f_code.co_filename
            if event == "call" and filename.startswith(ROOT_PREFIX) and len(self.calls) < 64:
                path = filename[len(ROOT_PREFIX):]
                if path not in test_files:
                    self.calls.add((path, frame.f_code.co_qualname.replace(".<locals>.", ".")))

        def pytest_collection_finish(self, session):
            if len(session.items) > MAX_TESTS:
                pytest.exit("FixForge supports at most 200 discovered tests per suite")
            self.collected = [self.identity(item) for item in session.items]

        def pytest_collectreport(self, report):
            if report.failed or report.skipped:
                self.import_errors += 1

        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_call(self, item):
            self.calls.clear()
            prior = sys.getprofile()
            sys.setprofile(self.trace_call)
            try:
                yield
            finally:
                sys.setprofile(prior)

        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_makereport(self, item, call):
            hook = yield
            report = hook.get_result()
            outcome, exception, category, frames = None, None, None, set()
            if report.skipped:
                outcome = "expected_failure" if hasattr(report, "wasxfail") else "skipped"
            elif hasattr(report, "wasxfail"):
                outcome = "unexpected_success"
            elif report.passed and report.when == "call":
                outcome = "passed"
            elif report.failed:
                outcome, category = "error", "test_error"
                if call.excinfo:
                    kind = call.excinfo.type
                    exception = kind.__name__
                    for entry in call.excinfo.traceback:
                        path = Path(str(entry.path)).absolute()
                        if path.is_relative_to(ROOT) and path.relative_to(ROOT).as_posix() not in test_files:
                            frames.add(path.relative_to(ROOT).as_posix())
                    if report.when != "call" or issubclass(kind, (ImportError, SyntaxError)):
                        category = "environment"
                    elif issubclass(kind, AssertionError):
                        outcome, category = "failed", "assertion"
                    elif frames:
                        category = "production_runtime"
            if outcome is None:
                return
            identity = self.identity(item)
            old = self.outcomes.get(identity)
            categories = set(old["failure_categories"]) if old else set()
            if category:
                categories.add(category)
            if not old or outcome != "passed":
                self.outcomes[identity] = dict(outcome=outcome, exception=exception, category=category,
                                               failure_categories=sorted(categories), production_frames=sorted(frames)[:8],
                                               production_calls=[dict(path=p, symbol=s) for p, s in sorted(self.calls)]
                                               if category and report.when == "call" else [])

    plugin = Evidence()
    config = Path("/tmp/fixforge-pytest.ini")
    config.write_text("[pytest]\npython_files = " + " ".join(plan["python_files"]) + "\n", encoding="utf-8")
    paths = plan["testpaths"] or ["."]
    if (ROOT / regression).is_file() and not any(
        p == regression or (ROOT / regression).is_relative_to(ROOT / p) for p in paths
    ):
        paths = [*paths, regression]
    # Explicit selection also discovers the fixed regression when custom python_files excludes its name.
    if (ROOT / regression).is_file() and regression not in paths:
        import fnmatch
        if not any(fnmatch.fnmatchcase(Path(regression).name, p) for p in plan["python_files"]):
            paths = [*paths, regression]
    code = pytest.main(["-c", str(config), "--rootdir", str(ROOT), "--confcutdir", str(ROOT),
                        "-p", "no:cacheprovider", "--color=no", "-q", *paths], plugins=[plugin])
    counts = collections.Counter(row["outcome"] for row in plugin.outcomes.values())
    return dict(report_version=2, tests=len(plugin.collected), test_ids=plugin.collected, outcomes=plugin.outcomes,
                failures=counts["failed"], errors=counts["error"], skipped=counts["skipped"],
                expected_failures=counts["expected_failure"], unexpected_successes=counts["unexpected_success"],
                import_errors=plugin.import_errors, successful=code == 0), int(code)


if len(sys.argv) > 2 and sys.argv[2] == "--sandbox":
    try:
        verify_isolation(os.environ["FIXFORGE_ISOLATION"])
    except (OSError, KeyError):
        raise SystemExit(78) from None
plan, python_version = (prepare_inputs(Path(sys.argv[3])) if len(sys.argv) > 3 else
                        ({"framework": "unittest", "pythonpath": [], "coverage": False}, sys.version.split()[0]))
if plan["framework"] == "pytest":
    # Load trusted third-party tools before exposing repository paths.
    import pytest
coverage = None
if plan["coverage"]:
    from coverage import Coverage
    coverage = Coverage(data_file=None, config_file=False, include=[ROOT_PREFIX + "*"],
                        omit=[str(ROOT / path) for path in [*plan["test_files"], "tests/*", "*/conftest.py"]])
    coverage.start()
sys.path.extend([str(ROOT), *(str(ROOT / path) for path in plan["pythonpath"])])
if plan["framework"] == "pytest":
    report, exit_code = pytest_report(plan)
else:
    report = unittest_report()
    exit_code = 0 if report["successful"] and report["tests"] > 0 else 1
report.update(framework=plan["framework"], python_version=python_version)
if coverage is not None:
    coverage.stop()
    files = {}
    for filename in sorted(coverage.get_data().measured_files()):
        path = Path(filename)
        if path.is_relative_to(ROOT):
            _, statements, _, missing, _ = coverage.analysis2(filename)
            files[path.relative_to(ROOT).as_posix()] = {"covered": len(statements) - len(missing),
                                                       "statements": len(statements)}
    report["coverage"] = files
print("FIXFORGE_RESULT=" + json.dumps(report), flush=True)
sys.exit(exit_code)
