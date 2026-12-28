"""A dataset a test declares is gone by the next test (evaluation 56, the
``test_datasets_open_one_at_a_time`` flake: ``t_domain_people`` leaked across
tests on one xdist worker). The two tests run in file order."""

from __future__ import annotations

from apps.datasets import registry
from apps.datasets.registry import DatasetDef


class _Resolver:
    def get(self, key: str) -> DatasetDef | None:
        return None

    def all(self) -> list[DatasetDef]:
        return []


_RESOLVER = _Resolver()


def test_a_test_declares_a_dataset_and_a_resolver() -> None:
    registry.register(DatasetDef(key="t_c4_leak", label="Leak", fn=lambda: [], columns=["a"]))
    registry.add_resolver(_RESOLVER)
    assert registry.get_def("t_c4_leak") is not None


def test_the_next_test_doesnt_see_them() -> None:
    assert registry.get_def("t_c4_leak") is None
    assert _RESOLVER not in registry._resolvers
