"""Dependency resolver for patch packages.

Resolves dependencies between patches using topological sort.
Handles requires, conflicts, and replaces relationships.
"""

import logging
import heapq
from typing import Dict, List, Set, Optional, Any
from dataclasses import dataclass, field
from enum import Enum

logger = logging.getLogger(__name__)


class DependencyError(Exception):
    """Raised when dependency resolution fails."""

    pass


class CircularDependencyError(DependencyError):
    """Raised when circular dependencies are detected."""

    pass


class MissingDependencyError(DependencyError):
    """Raised when a required dependency cannot be found."""

    pass


class ConflictError(DependencyError):
    """Raised when conflicting packages are detected."""

    pass


class DependencyType(str, Enum):
    """Types of package dependencies."""

    REQUIRES = "requires"  # Hard dependency - must be installed
    RECOMMENDS = "recommends"  # Soft dependency - recommended
    CONFLICTS = "conflicts"  # Cannot be installed together
    REPLACES = "replaces"  # This package replaces another
    PROVIDES = "provides"  # This package provides a virtual package


@dataclass
class PackageMetadata:
    """Metadata for a patch/package."""

    package_id: str
    name: str
    version: str
    requires: List[str] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)
    replaces: List[str] = field(default_factory=list)
    provides: List[str] = field(default_factory=list)
    dependencies: Dict[str, List[str]] = field(default_factory=dict)


class DependencyResolver:
    """Resolves dependencies between patches."""

    def __init__(self, packages: Dict[str, PackageMetadata]):
        """
        Initialize resolver with available packages.

        Args:
            packages: Dictionary mapping package IDs to their metadata
        """
        self.packages = packages
        self._dep_graph: Dict[str, Set[str]] = {}
        self._reverse_graph: Dict[str, Set[str]] = {}
        self._build_graph()

    def _build_graph(self):
        """Build the dependency graph and reverse graph."""
        for pkg_id, pkg in self.packages.items():
            self._dep_graph[pkg_id] = set()
            for dep in pkg.requires:
                if dep in self.packages:
                    self._dep_graph[pkg_id].add(dep)
                else:
                    logger.warning(f"Package {pkg_id} requires unknown package {dep}")

        # Build reverse dependency graph: packages that depend on each package
        self._reverse_graph: Dict[str, Set[str]] = {
            pkg_id: set() for pkg_id in self.packages
        }
        for pkg_id, deps in self._dep_graph.items():
            for dep in deps:
                self._reverse_graph[dep].add(pkg_id)

    def _topological_sort(self) -> List[str]:
        """
        Perform topological sort using Kahn's algorithm.

        Returns:
            List of package IDs in dependency order

        Raises:
            CircularDependencyError: If circular dependencies exist
        """
        # The edges point from a package to its prerequisites. Count the
        # prerequisites, not incoming dependents.
        in_degree = {pkg_id: len(deps) for pkg_id, deps in self._dep_graph.items()}
        queue = [pkg_id for pkg_id, degree in in_degree.items() if degree == 0]
        heapq.heapify(queue)
        result = []
        while queue:
            pkg_id = heapq.heappop(queue)
            result.append(pkg_id)
            for dependent in self._reverse_graph.get(pkg_id, set()):
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    heapq.heappush(queue, dependent)

        # Check for cycles
        if len(result) != len(self._dep_graph):
            remaining = set(self._dep_graph.keys()) - set(result)
            raise CircularDependencyError(
                f"Circular dependency detected involving: {remaining}"
            )

        return result

    def resolve(
        self,
        requested_packages: List[str],
        include_optional: bool = False,
    ) -> List[str]:
        """
        Resolve dependencies and return packages in installation order.

        Args:
            requested_packages: List of package IDs to install
            include_optional: Whether to include recommended packages

        Returns:
            List of package IDs in dependency resolution order

        Raises:
            MissingDependencyError: If a required dependency is missing
            ConflictError: If conflicting packages are detected
        """
        # Traverse the complete required dependency closure. Unknown
        # requested IDs and missing prerequisites are errors, not success.
        if len(self.packages) > 10000 or len(requested_packages) > 10000:
            raise DependencyError("Package graph exceeds planning limit")
        packages_to_resolve: Set[str] = set()
        pending = list(requested_packages)
        while pending:
            pkg_id = pending.pop()
            if pkg_id in packages_to_resolve:
                continue
            if pkg_id not in self.packages:
                raise MissingDependencyError(f"Missing package metadata: {pkg_id}")
            pkg = self.packages[pkg_id]
            packages_to_resolve.add(pkg_id)
            pending.extend(pkg.requires)
            if include_optional:
                pending.extend(dep for dep in pkg.dependencies.get("recommends", [])
                               if dep in self.packages)

        # Check for conflicts
        self._check_conflicts(packages_to_resolve)

        # Build subgraph for requested packages
        resolved_packages = {}
        for pkg_id in packages_to_resolve:
            if pkg_id in self.packages:
                resolved_packages[pkg_id] = self.packages[pkg_id]

        # Create resolver for subgraph and sort
        resolver = DependencyResolver(resolved_packages)

        try:
            return resolver._topological_sort()
        except CircularDependencyError as e:
            raise CircularDependencyError(f"Cannot resolve dependencies: {str(e)}")

    def _check_conflicts(self, packages: Set[str]) -> None:
        """Check for conflicting packages."""
        for pkg_id in packages:
            if pkg_id not in self.packages:
                continue

            pkg = self.packages[pkg_id]
            # Replacements need an installed-state/removal plan; never
            # infer that both packages can safely be installed together.
            conflicts = (set(pkg.conflicts) | set(pkg.replaces)) & packages
            if conflicts:
                raise ConflictError(f"Package {pkg_id} conflicts with: {conflicts}")

    def get_install_order(self, package_id: str) -> List[str]:
        """
        Get installation order for a single package and its dependencies.

        Args:
            package_id: Package to get order for

        Returns:
            List of packages in installation order
        """
        return self.resolve([package_id])


async def resolve_dependencies(
    package_ids: List[str],
    packages_metadata: Optional[Dict[str, PackageMetadata]] = None,
) -> List[str]:
    """
    Resolve package dependencies asynchronously.

    Args:
        package_ids: List of package IDs to resolve
        packages_metadata: Optional metadata (would normally fetch from DB)

    Returns:
        List of package IDs in installation order
    """
    if packages_metadata is None:
        packages_metadata = {}

    resolver = DependencyResolver(packages_metadata)
    return resolver.resolve(package_ids)


def parse_package_metadata(package_data: Dict[str, Any]) -> PackageMetadata:
    """Parse package metadata from dictionary."""
    if not isinstance(package_data, dict):
        raise DependencyError("Package metadata must be an object")
    for key in ("id", "name", "version"):
        value = package_data.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise DependencyError(f"Invalid package metadata: {key}")
    for key in ("requires", "conflicts", "replaces", "provides"):
        values = package_data.get(key, [])
        if (not isinstance(values, list) or len(values) > 1000
                or any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in values)):
            raise DependencyError(f"Invalid package metadata: {key}")
    dependencies = package_data.get("dependencies", {})
    if not isinstance(dependencies, dict) or any(
        not isinstance(values, list) or len(values) > 1000
        or any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in values)
        for values in dependencies.values()
    ):
        raise DependencyError("Invalid dependency metadata")
    return PackageMetadata(
        package_id=package_data["id"],
        name=package_data.get("name", ""),
        version=package_data.get("version", ""),
        requires=package_data.get("requires", []),
        conflicts=package_data.get("conflicts", []),
        replaces=package_data.get("replaces", []),
        provides=package_data.get("provides", []),
        dependencies=package_data.get("dependencies", {}),
    )


def build_dependency_tree(
    packages: Dict[str, PackageMetadata],
    root_package: str,
) -> Dict[str, Any]:
    """
    Build a dependency tree for visualization.

    Args:
        packages: Available packages
        root_package: Root package to build tree from

    Returns:
        Nested dictionary representing dependency tree
    """

    def _build_node(pkg_id: str, visited: Set[str]) -> Dict[str, Any]:
        if pkg_id in visited:
            return {"circular": True, "package": pkg_id}

        visited.add(pkg_id)

        if pkg_id not in packages:
            return {"missing": True, "package": pkg_id}

        pkg = packages[pkg_id]
        return {
            "package": pkg_id,
            "version": pkg.version,
            "dependencies": [_build_node(dep, visited.copy()) for dep in pkg.requires],
        }

    return _build_node(root_package, set())
