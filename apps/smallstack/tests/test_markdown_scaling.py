"""Render time grows linearly with the number of links in a paragraph
(evaluation 56, H4-4).

Python-Markdown 3.11 rebuilt its closing-bracket table after every link it
turned into a placeholder, so one paragraph of 5,000 images took 68-91 s in
the renderer the blog and runbook use. ``LinearLinksExtension`` keeps the
table across those rebuilds.

The timing checks compare N against 8N, best of three runs each: linear
work takes about 8x as long, the quadratic renderer about 64x. The bound of
24x leaves a slow or busy CI box room on both sides (at N vs 4N with an 8x
bound, one busy -n auto run read a linear shape at 10-12x: evaluation 56,
H5-2), and a miss is tried again twice, after a pause, before it fails.
"""

import time
from collections.abc import Callable

import pytest

from apps.help.utils import render_markdown as help_render
from apps.smallstack.transforms import _bracket_ends, render_markdown

N = 400
SCALE = 8  # the large input is SCALE x N: linear work takes ~8x, quadratic ~64x
BOUND = 24  # fail above this ratio

SHAPES: dict[str, Callable[[int], str]] = {
    "images": lambda n: " ".join("![i](x.png)" for _ in range(n)),
    "links": lambda n: " ".join(f"[l{i}](/y/{i})" for i in range(n)),
    "linked_images": lambda n: " ".join(f"[![i](/a.png)](/y/{i})" for i in range(n)),
    "reference_links": lambda n: " ".join(f"[l{i}][r]" for i in range(n)) + "\n\n[r]: /x",
    "unclosed_then_links": lambda n: " ".join(f"[ [l{i}](/y)" for i in range(n)),
    "unclosed_brackets": lambda n: "[" * (25 * n),
}

RENDERERS: dict[str, Callable[[str], object]] = {
    "hardened": lambda text: render_markdown(text),
    "help": lambda text: help_render(text),
}


def _best_of_three(render: Callable[[str], object], text: str) -> float:
    """CPU seconds, not wall time: a worker the box sets aside doesn't count."""
    best = float("inf")
    for _ in range(3):
        started = time.process_time()
        render(text)
        best = min(best, time.process_time() - started)
    return best


@pytest.mark.parametrize("renderer", sorted(RENDERERS))
@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_render_time_grows_linearly_with_links_in_a_paragraph(shape: str, renderer: str) -> None:
    make, render = SHAPES[shape], RENDERERS[renderer]
    small_text, large_text = make(N), make(SCALE * N)
    timings = []
    # Up to three tries: a busy box (the suite under xdist) can stall one,
    # but quadratic work misses the bound every time.
    for attempt in range(3):
        if attempt:
            time.sleep(1.0 * attempt)  # let a load spike pass rather than retry into it
        small = _best_of_three(render, small_text)
        large = _best_of_three(render, large_text)
        # 0.05 s of slack so a tiny `small` can't make the ratio flaky.
        if large < BOUND * small + 0.05:
            return
        timings.append(f"{small:.3f}s vs {large:.3f}s")
    pytest.fail(f"{shape}/{renderer}: {N} against {SCALE * N} took {'; '.join(timings)}")


def test_five_thousand_images_in_one_paragraph_render_promptly() -> None:
    """H4's input, end to end: a generous bound (the fixed renderer takes
    about 0.1 s; before, 68 s or more)."""
    body = " ".join("![i](x.png)" for _ in range(5000))
    started = time.perf_counter()
    html = render_markdown(body)["html"]
    assert time.perf_counter() - started < 10
    assert html.count('<img alt="i" src="x.png"') == 5000


def test_links_render_as_before() -> None:
    html = render_markdown("[a [b] c](/x) ![i](y.png) [r][] [open [x](/z)\n\n[r]: /ref", toc=False)["html"]
    assert html == (
        '<p><a href="/x">a [b] c</a> <img alt="i" src="y.png" /> <a href="/ref">r</a> [open <a href="/z">x</a></p>'
    )


@pytest.mark.parametrize("text", ["", "[", "]", "[]", "[[]", "[]]", "a[b[c]d]e]f", "[[[x]]] ] [", "]][[a]b]"])
def test_bracket_ends_match_python_markdown(text: str) -> None:
    from markdown.inlinepatterns import LinkInlineProcessor

    expected = getattr(LinkInlineProcessor, "_findBracketEnds", None)
    if expected is None:  # Python-Markdown before 3.11: check by hand
        for index, end in enumerate(_bracket_ends(text)):
            depth = 0
            for pos in range(index, len(text)):
                depth += {"[": 1, "]": -1}.get(text[pos], 0)
                if depth < 0:
                    assert end == pos + 1
                    break
            else:
                assert end is None
        return
    assert _bracket_ends(text) == expected(text)
