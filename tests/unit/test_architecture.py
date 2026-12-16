"""Architecture contracts that keep the acceptance system small and singular."""

from unit.support import *  # noqa: F403

import builtins
import dis
import importlib
import types
import tarfile
import warnings

from business.acceptance import _parser
from framework.guest_driver import GuestUiDriver


class TestSystemArchitectureTests(unittest.TestCase):
    def test_top_level_layout_exposes_only_the_six_layers_and_entrypoint(self):
        actual = {
            item.name
            for item in ROOT.iterdir()
            if item.name != "__pycache__"
        }
        self.assertEqual(
            {
                "README.md",
                "assertions",
                "business",
                "cases",
                "fixtures",
                "framework",
                "run.py",
                "unit",
            },
            actual,
        )

    def test_framework_contains_mechanisms_not_product_workflows(self):
        self.assertFalse((ROOT / "framework/runner.py").exists())
        self.assertFalse((ROOT / "framework/feature_runner.py").exists())
        self.assertTrue((ROOT / "business/install/runner.py").is_file())
        self.assertTrue((ROOT / "business/desktop/runner.py").is_file())


    def test_makefile_exposes_one_complete_test_target(self):
        makefile = (ROOT.parent / "makefile").read_text(encoding="utf-8")
        targets = re.findall(r"^(test[^: ]*):", makefile, re.MULTILINE)
        self.assertEqual(["test"], targets)
        recipe = makefile[makefile.index("test:\n") :]
        self.assertIn("unittest discover", recipe)
        self.assertIn("python3 tests/run.py --iso", recipe)

    def test_default_selection_is_the_complete_architecture_inventory(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        registry = FeatureSuiteRegistry.load(ROOT / "cases/desktop.json", matrix)
        for architecture in Architecture:
            with self.subTest(architecture=architecture.value):
                scenarios = matrix.select(architecture, ())
                suites = registry.select(architecture)
                self.assertEqual(
                    {item.id for item in matrix.scenarios if item.supports(architecture)},
                    {item.id for item in scenarios},
                )
                self.assertEqual(
                    {item.id for item in registry.suites if item.supports(architecture)},
                    {item.id for item in suites},
                )


class GuestUiDriverPackagingTests(unittest.TestCase):
    def test_font_driver_uses_the_host_upload_location(self):
        source = (ROOT / "assertions/guest/ui/files.py").read_text(encoding="utf-8")
        self.assertIn(
            'Path(__file__).resolve().parent.parent / "font_fixture.py"',
            source,
        )
        install = _source_tree(ROOT / "business/install")
        self.assertIn('f"{remote_root}/font_fixture.py"', install)

    def test_every_guest_function_has_its_cross_module_globals(self):
        package = ROOT / "assertions/guest/ui"
        failures = {}
        for path in sorted(package.glob("*.py")):
            if path.name == "__init__.py":
                continue
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                module = importlib.import_module(f"assertions.guest.ui.{path.stem}")
            for name, function in vars(module).items():
                if not isinstance(function, types.FunctionType):
                    continue
                if function.__module__ != module.__name__:
                    continue
                missing = _missing_function_globals(
                    function.__code__,
                    vars(module),
                )
                if missing:
                    failures[f"{path.name}:{name}"] = sorted(missing)
        self.assertEqual({}, failures)

    def test_upload_deploys_the_entrypoint_and_every_ui_module(self):
        driver = GuestUiDriver(ROOT / "assertions/guest")
        contents = {}
        modes = {}
        uploaded_destinations = []

        def capture_archive(source, destination, mode):
            uploaded_destinations.append(destination)
            self.assertRegex(
                destination,
                r"^/run/anduinos-acceptance-driver-cache/[0-9a-f]{64}\.tar\.xz$",
            )
            self.assertEqual(0o644, mode)
            with tarfile.open(source, "r:xz") as archive:
                for member in archive.getmembers():
                    contents[member.name] = archive.extractfile(member).read()
                    modes[member.name] = member.mode

        console = SimpleNamespace(
            run=Mock(return_value=CommandResult("driver-cache=miss\n", 0)),
            upload=Mock(side_effect=capture_archive),
        )
        driver.upload(console, "/run/anduinos-acceptance")

        expected = {"atspi_driver.py": driver.entry_point.read_bytes()}
        expected.update({
            f"ui/{path.name}": path.read_bytes()
            for path in (driver.source / "ui").glob("*.py")
        })
        self.assertEqual(expected, contents)
        self.assertEqual(0o755, modes.pop("atspi_driver.py"))
        self.assertTrue(all(mode == 0o644 for mode in modes.values()))
        console.upload.assert_called_once()
        cache_path = uploaded_destinations[0]
        self.assertEqual(2, len(console.run.call_args_list))
        self.assertIn("install -d -m 0755 /run/anduinos-acceptance/ui", console.run.call_args_list[0].args[0])
        self.assertEqual(
            call(f"tar --no-same-owner -xJf {cache_path} -C /run/anduinos-acceptance"),
            console.run.call_args_list[1],
        )

    def test_upload_reuses_verified_guest_run_cache_without_resending(self):
        driver = GuestUiDriver(ROOT / "assertions/guest")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            uploads = []

            def fake_run(script, **_kwargs):
                rewritten = script.replace(
                    "/run/anduinos-acceptance",
                    str(root / "run/anduinos-acceptance"),
                )
                result = subprocess.run(
                    ["bash", "-c", rewritten],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=True,
                )
                return CommandResult(result.stdout, result.returncode)

            def fake_upload(source, destination, mode=0o600):
                uploads.append(destination)
                target = Path(
                    destination.replace(
                        "/run/anduinos-acceptance",
                        str(root / "run/anduinos-acceptance"),
                    )
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                target.chmod(mode)

            console = SimpleNamespace(run=fake_run, upload=fake_upload)
            # First upload populates /run cache and extracts to dir A.
            driver.upload(console, "/run/anduinos-acceptance-a")
            self.assertEqual(1, len(uploads))
            self.assertTrue((root / "run/anduinos-acceptance-a/atspi_driver.py").is_file())
            self.assertTrue((root / "run/anduinos-acceptance-a/ui/core.py").is_file())

            # Second upload to dir B hits the verified SHA-256 cache with zero transfer.
            driver.upload(console, "/run/anduinos-acceptance-b")
            self.assertEqual(1, len(uploads))
            self.assertTrue((root / "run/anduinos-acceptance-b/atspi_driver.py").is_file())
            self.assertTrue((root / "run/anduinos-acceptance-b/ui/core.py").is_file())

            # Corrupting the cached archive forces a fresh upload.
            cached_local = Path(
                uploads[0].replace(
                    "/run/anduinos-acceptance",
                    str(root / "run/anduinos-acceptance"),
                )
            )
            cached_local.write_bytes(b"corrupted")
            driver.upload(console, "/run/anduinos-acceptance-c")
            self.assertEqual(2, len(uploads))
            self.assertTrue((root / "run/anduinos-acceptance-c/atspi_driver.py").is_file())


def _missing_function_globals(code, namespace):
    missing = {
        instruction.argval
        for instruction in dis.get_instructions(code)
        if instruction.opname == "LOAD_GLOBAL"
        and instruction.argval not in namespace
        and not hasattr(builtins, instruction.argval)
    }
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            missing.update(_missing_function_globals(constant, namespace))
    return missing
