import main
def test_discovers_python_implementation_import():
    files = [{
        "path": "tests/test_orders.py",
        "content": "from services.orders import create_order\n",
    }]
    paths = main.discover_implementation_paths(files)
    assert "services/orders.py" in paths


def test_discovers_javascript_typescript_relative_import():
    files = [{
        "path": "tests/math.test.ts",
        "content": 'import { add } from "../src/math";\n',
    }]
    paths = main.discover_implementation_paths(files)
    assert "src/math.ts" in paths


def test_discovers_java_class_import():
    files = [{
        "path": "tests/CalculatorTest.java",
        "content": "import com.example.Calculator;\n",
    }]
    paths = main.discover_implementation_paths(files)
    assert "com/example/Calculator.java" in paths


def test_discovers_cpp_local_include():
    files = [{
        "path": "tests/test_parser.cpp",
        "content": '#include "parser.hpp"\n',
    }]
    paths = main.discover_implementation_paths(files)
    assert "parser.hpp" in paths


def test_discovers_go_internal_package_import():
    files = [{
        "path": "tests/service_test.go",
        "content": 'import "github.com/acme/project/internal/calc"\n',
    }]
    paths = main.discover_implementation_paths(files)
    assert any(path.endswith("/internal/calc.go") for path in paths)


def test_discovers_rust_module_declaration():
    files = [{
        "path": "tests/integration.rs",
        "content": "mod calculator;\n",
    }]
    paths = main.discover_implementation_paths(files)
    assert "calculator.rs" in paths


def test_discovers_php_relative_include():
    files = [{
        "path": "tests/test_checkout.php",
        "content": "require_once './src/Checkout.php';\n",
    }]
    paths = main.discover_implementation_paths(files)
    assert any(path.endswith("src/Checkout.php") for path in paths)


def test_discovers_ruby_relative_import():
    files = [{
        "path": "tests/checkout_test.rb",
        "content": "require_relative '../lib/checkout'\n",
    }]
    paths = main.discover_implementation_paths(files)
    assert "lib/checkout.rb" in paths


def test_discovery_rejects_unsafe_import_paths():
    files = [{
        "path": "tests/test_safe.py",
        "content": "from .. .. secret import data\n",
    }]
    paths = main.discover_implementation_paths(files)
    assert all(".." not in path.split("/") for path in paths)


def test_discovery_respects_source_file_limit():
    files = [{
        "path": "tests/test_many.py",
        "content": (
            "import alpha\n"
            "import beta\n"
            "import gamma\n"
            "import delta\n"
            "import epsilon\n"
            "import zeta\n"
        ),
    }]
    paths = main.discover_implementation_paths(files)
    assert len(paths) <= main.MAX_SOURCE_FILES
