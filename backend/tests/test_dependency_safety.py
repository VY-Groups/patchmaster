"""Dependency graph and security-only classification regressions."""
import asyncio
from types import SimpleNamespace

import pytest
from api.dependency_resolver import (
    PackageMetadata, DependencyResolver, MissingDependencyError,
    CircularDependencyError, ConflictError, DependencyError, parse_package_metadata,
)
from api.policies import ResolveDependenciesRequest, resolve_policy_dependencies
from agent.agent_parts.managers import BasePackageManager


def package(name, **kwargs):
    return PackageMetadata(package_id=name, name=name, version="1.0", **kwargs)


def test_transitive_dependencies_precede_dependents():
    packages = {"app": package("app", requires=["lib"]),
                "lib": package("lib", requires=["runtime"]),
                "runtime": package("runtime")}
    assert DependencyResolver(packages).resolve(["app"]) == ["runtime", "lib", "app"]


def test_missing_cycle_and_replacement_refused():
    with pytest.raises(MissingDependencyError):
        DependencyResolver({"app": package("app", requires=["missing"])}).resolve(["app"])
    with pytest.raises(MissingDependencyError):
        DependencyResolver({}).resolve(["unknown"])
    with pytest.raises(CircularDependencyError):
        DependencyResolver({"a": package("a", requires=["b"]),
                            "b": package("b", requires=["a"])}).resolve(["a"])
    with pytest.raises(ConflictError):
        DependencyResolver({"a": package("a", replaces=["b"]), "b": package("b")}).resolve(["a", "b"])


def test_invalid_dependency_metadata():
    with pytest.raises(DependencyError):
        parse_package_metadata({"id": "a", "name": "a", "version": "1", "requires": "b"})


def test_api_awaits_dependency_resolution():
    body = ResolveDependenciesRequest(packages=[
        {"id": "app", "name": "app", "version": "1", "requires": ["lib"]},
        {"id": "lib", "name": "lib", "version": "1"},
    ])
    result = asyncio.run(resolve_policy_dependencies(body, SimpleNamespace()))
    assert result["resolved_order"] == ["lib", "app"]
    assert result["compatibility"] == "unverified"


def test_insecure_or_missing_security_classification_refuses(monkeypatch):
    monkeypatch.setenv("CONTROLLER_URL", "http://example.test")
    monkeypatch.delenv("AGENT_TOKEN", raising=False)
    manager = SimpleNamespace(_get_host_id=lambda: 1)
    with pytest.raises(RuntimeError, match="HTTPS"):
        BasePackageManager._filter_security_packages(manager, ["sample"])
