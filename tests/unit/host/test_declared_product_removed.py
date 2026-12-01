"""``DeclaredProduct`` is gone: both import paths name its replacements; no class is both."""

import importlib
import inspect
import pkgutil

import pytest

import otto.host
from otto.host.dev_tool import DevTool
from otto.host.product import Product

MESSAGE = (
    "DeclaredProduct was removed in otto 0.21.0: subclass otto.host.ShellProduct for a "
    "[[products]] class, or otto.host.ShellTool for a [[dev_tools]] class"
)


def test_importing_it_from_otto_host_names_the_replacements():
    with pytest.raises(ImportError) as caught:
        from otto.host import DeclaredProduct  # noqa: F401
    assert str(caught.value) == MESSAGE


def test_importing_it_from_its_old_module_names_the_replacements():
    import otto.host.declared_product  # the module itself still imports

    with pytest.raises(ImportError) as caught:
        from otto.host.declared_product import DeclaredProduct  # noqa: F401
    assert str(caught.value) == MESSAGE
    assert otto.host.declared_product.REMOVED_MESSAGE == MESSAGE


def test_it_is_not_listed_among_the_exports():
    assert "DeclaredProduct" not in otto.host.__all__
    assert "DeclaredProduct" not in dir(otto.host)


def test_no_class_in_otto_host_is_both_a_product_and_a_dev_tool():
    both = []
    for info in pkgutil.iter_modules(otto.host.__path__, prefix="otto.host."):
        module = importlib.import_module(info.name)
        for _, obj in inspect.getmembers(module, inspect.isclass):
            in_module = obj.__module__ == module.__name__
            if in_module and issubclass(obj, Product) and issubclass(obj, DevTool):
                both.append(f"{obj.__module__}.{obj.__qualname__}")
    assert both == []
