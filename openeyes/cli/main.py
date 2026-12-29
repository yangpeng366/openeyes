"""`eyes` CLI entrypoint.

Usage:
    eyes windows list [--title-contains <str>] [--class-name <str>] [--regex <re>]
    eyes focus  --window <hwnd> [--dry-run|--go] [--json]
    eyes scene  --window <hwnd> [--source auto|uia|ocr] [--max-items N] [--json]
    eyes capture --window <hwnd>|--screen --out <png> [--json]
    eyes detect --window <hwnd> [--restore] [--pretty] [--name-contains <str>]
                [--control-type <str>] [--regex <re>]
    eyes click  --window <hwnd> [--name-contains <str>] [--control-type <str>]
                [--regex <re>] [--x N --y N] [--dry-run|--go]
                [--button left|right|middle] [--double] [--return-to-origin]
                [--method auto|invoke|message|pixel|foreground] [--budget N]
    eyes grid   --window <hwnd> --row R --col C [--rows N --cols N] [--dry-run|--go]
    eyes hotkey [--combo ctrl+a]      # or: eyes send hotkey --combo ctrl+a
    eyes type   --text <str> [--interval N]
    eyes record replay <trajectory.jsonl> [--live] [--json]
    eyes record export <trajectory.jsonl> --skill-dir <dir> [--description TEXT] [--force] [--json]
    eyes version

Default click behavior is **dry-run**. Pass --go to actually click.
The JSON output says what the click cost: method, physical_input,
focus_stolen, cursor_moved. The rungs that reach for your pointer are
paid for from --budget (0 = never, the default).
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from openeyes import __version__
from openeyes.agent.errors import INPUT_UNAVAILABLE, INPUT_UNCONFIRMED
from openeyes.cli.output import emit_error, emit_json, render_table, wants_json
from openeyes.cli.trust_command import trust as trust_command
from openeyes.core.actuator import click_xy, send_hotkey, type_text
from openeyes.core.capture import capture_screen, capture_window
from openeyes.core.focus import focus_window_checked
from openeyes.core.selector import (
    detect_elements,
    find_elements,
    selector_guard,
)
from openeyes.core.trust import authorize_action
from openeyes.core.windows import find_window, foreground_window

if TYPE_CHECKING:
    from openeyes.core.schema import Element


def json_option(f):
    """Add the global --json switch to a command.

    The group declares it, and Click hands the value down through
    ``ctx.obj``; this decorator lets a subcommand also accept it after
    its own name, so neither call order surprises a caller.
    """
    return click.option(
        "--json", "as_json", is_flag=True, default=False,
        help="machine-readable JSON output",
    )(f)


def _safe_echo(message: str, err: bool = False) -> None:
    """Print without aborting on characters the console cannot encode.

    Windows consoles often run under a GBK code page while trajectories carry
    characters such as U+200B. Replace what the stream cannot represent instead
    of turning a report into a UnicodeEncodeError traceback.
    """
    try:
        click.echo(message, err=err)
    except UnicodeEncodeError:
        stream = sys.stderr if err else sys.stdout
        encoding = getattr(stream, "encoding", None) or "utf-8"
        click.echo(
            message.encode(encoding, errors="replace").decode(
                encoding, errors="replace"
            ),
            err=err,
        )


@click.group()
@click.version_option(version=__version__, prog_name="eyes")
@click.option("--json", "as_json", is_flag=True,
              help="machine-readable JSON output (works before or after "
                   "the subcommand)")
@click.pass_context
def cli(ctx: click.Context, as_json: bool) -> None:
    """OpenEyes — AI-friendly computer-use primitives."""
    # A global --json: `eyes --json detect ...` and `eyes detect ... --json`
    # must both work, so the flag is propagated to every subcommand.
    ctx.ensure_object(dict)
    ctx.obj["as_json"] = as_json


cli.add_command(trust_command)


# ----- windows --------------------------------------------------------------

@cli.group()
def windows() -> None:
    """List / find top-level windows."""


@windows.command("list")
@click.option("--title-contains")
@click.option("--class-name")
@click.option("--regex")
@json_option
def windows_list(title_contains: str | None, class_name: str | None,
                 regex: str | None, as_json: bool) -> None:
    """Enumerate visible top-level windows."""
    try:
        wins = find_window(title_contains=title_contains,
                           class_name=class_name, regex=regex)
    except Exception as exc:
        emit_error(f"could not enumerate windows: {exc}", code=4)
        return
    payload = {"ok": True, "count": len(wins),
               "windows": [w.to_dict() for w in wins]}
    if as_json or wants_json():
        emit_json(payload)
        return
    if not wins:
        click.echo("  (no matching window)")
        return
    render_table(
        ["hwnd", "title", "class", "pid", "x", "y", "w", "h"],
        [[w.hwnd, w.title, w.class_name, w.pid, w.x, w.y, w.w, w.h]
         for w in wins],
    )


# ----- focus ---------------------------------------------------------------

def _focus_exit_code(error_code: str | None) -> int:
    """Map a structured focus failure onto the CLI's exit-code contract."""
    if error_code == "INVALID_HWND":
        return 3
    if error_code in ("BACKEND_ERROR", "UNSUPPORTED_PLATFORM"):
        return 4
    return 5


@cli.command()
@click.option("--window", "hwnd", type=int, required=True,
              help="target top-level hwnd (see `eyes windows list`)")
@click.option("--dry-run", "dry_run", is_flag=True,
              help="inspect and report without taking focus (the default); "
                   "accepted so scripts can say it out loud")
@click.option("--go", "go", is_flag=True,
              help="actually call the focus primitive. Default is dry-run.")
@click.option("--restore", "restore", is_flag=True,
              help="un-minimise the target before focusing (visible change)")
@json_option
def focus(hwnd: int, dry_run: bool, go: bool, restore: bool,
          as_json: bool) -> None:
    """Bring an existing top-level window to the foreground, verifiably.

    Dry-run by default. ``--go`` calls the existing OpenEyes focus
    primitive, then reads the foreground again. ``focused`` is true only
    when the target is observed in front; a primitive that returns true
    but loses the foreground is reported as FOCUS_STOLEN.
    """

    report = focus_window_checked(
        hwnd, dry_run=not (go and not dry_run), restore=restore,
    )
    if as_json or wants_json():
        emit_json(report)
    elif report["ok"]:
        if report["reason"] == "dry-run":
            click.echo(
                f"[dry-run] would focus hwnd={hwnd} "
                f"(foreground_before={report['foreground_before']}, "
                f"target_already_focused={str(report['focused']).lower()})"
            )
        elif report["reason"] == "already-foreground":
            click.echo(f"hwnd={hwnd} is already foreground")
        else:
            click.echo(
                f"focused hwnd={hwnd} "
                f"(foreground {report['foreground_before']} -> "
                f"{report['foreground_after']})"
            )
    else:
        click.echo(f"error: {report['error']}", err=True)
    if not report["ok"]:
        sys.exit(_focus_exit_code(report["error_code"]))


# ----- anchors --------------------------------------------------------------
# ----- scene ----------------------------------------------------------------

def _scene_exit_code(error_code: str | None) -> int:
    """Map a scene receipt onto the CLI exit-code contract.

    2 = the caller's arguments are wrong, 3 = nothing to read there,
    4 = this machine could not read it, 5 = the window is not in a state
    that can be read (minimised, behind another window).
    """
    if error_code in {"INVALID_SOURCE", "INVALID_REGION"}:
        return 2
    if error_code in {"INVALID_HWND", "UIA_EMPTY", "SCENE_FILTERED_EMPTY",
                     "UIA_UNAVAILABLE"}:
        return 3
    if error_code in {"OCR_UNAVAILABLE", "CAPTURE_FAILED"}:
        return 4
    if error_code in {"WINDOW_MINIMIZED", "UNVERIFIED_FRAME"}:
        return 5
    return 4


@cli.command()
@click.option("--window", "hwnd", type=int, required=True,
              help="target top-level hwnd (see `eyes windows list`)")
@click.option("--source", type=click.Choice(["auto", "uia", "ocr"]),
              default="auto", show_default=True,
              help="auto = accessibility tree plus OCR; uia = tree only (never OCR); "
                   "ocr = pixels only")
@click.option("--max-items", "max_items", type=int, default=250,
              show_default=True, help="cap on the elements reported")
@click.option("--no-shapes", "no_shapes", is_flag=True,
              help="skip the OpenCV shape pass (and the capture it would need)")
@click.option("--format", "fmt", type=click.Choice(["text", "json"]),
              default="text", show_default=True,
              help="text digest (default) or the full scene")
@json_option
def scene(hwnd: int, source: str, max_items: int, no_shapes: bool, fmt: str,
          as_json: bool) -> None:
    """Describe a window as text, for agents that cannot see images.

    Reads the accessibility tree when the app has one, OCR when it does not,
    and OpenCV shapes for the controls that carry no text.  The answer is a
    list of elements with names and coordinates - not a picture.  Read-only.

    Every bbox/center is window-relative physical pixels, in the grid
    `window.size` describes (always the window rectangle; a frame captured at
    another pixel density is resampled into it); the digest header prints the
    window's screen origin so a centre can be turned into an absolute point by
    adding it once.  `--source uia`
    reads the accessibility tree only: OCR is never initialised, not even as
    a screen-grab fallback, and no frame is grabbed or OpenCV shape reported -
    visual features belong to a pixel tier.  `--source ocr` reads pixels only
    and never quietly switches to the tree.  A screen
    grab that cannot be proven to be this window is never read (its OCR is
    suppressed), and a failure prints `失败 <error_code>: <reason>` and exits
    non-zero (2 bad arguments, 3 nothing there, 4 cannot read, 5 window
    state).
    """
    from openeyes.core.scene import describe_window
    from openeyes.core.scene_text import render_scene

    payload = describe_window(
        hwnd, source=source, include_shapes=not no_shapes, max_items=max_items,
    )
    payload["text_digest"] = render_scene(payload)
    if as_json or wants_json() or fmt == "json":
        emit_json(payload)
    else:
        _safe_echo(payload["text_digest"])
    if not payload.get("ok", True):
        sys.exit(_scene_exit_code(payload.get("error_code")))



def _anchor_exit_code(error_code: str | None, operation: str = "find") -> int:
    """Map an anchor receipt onto the CLI exit-code contract."""
    if error_code in {"ANCHOR_NOT_FOUND", "ANCHOR_AMBIGUOUS", "ANCHOR_WEAK",
                     "ANCHOR_TIMEOUT"}:
        return 3
    if error_code == "INVALID_HWND":
        return 5 if operation == "click" else 3
    if error_code in {"FOREGROUND_MISMATCH", "WINDOW_MINIMIZED",
                     "TARGET_OCCLUDED", "CLICK_FAILED"}:
        return 5
    if error_code == "FRAME_UNSTABLE":
        return 5
    if error_code in {"ANCHOR_STORE_NOT_FOUND", "ANCHOR_TEMPLATE_MISSING",
                     "CAPTURE_FAILED"}:
        return 4
    return 5 if operation == "click" else 4


def _anchor_payload_error(payload: dict, *, operation: str,
                          suffix: str | None = None) -> None:
    """Emit a structured anchor failure, preserving checks and hits.

    ``suffix`` carries a text-tier clause the receipt's own ``error`` string
    does not hold (today only the wait's roi roll-up), appended with ``"; "``
    so the failure line answers the same question the success line does.
    """
    message = payload.get("error") or payload.get("reason") or "anchor operation failed"
    if suffix:
        message = f"{message}; {suffix}"
    extra = {key: value for key, value in payload.items()
             if key not in {"ok", "error"}}
    emit_error(str(message), code=_anchor_exit_code(payload.get("error_code"), operation),
               **extra)


@cli.group()
def anchor() -> None:
    """Persistent OpenCV template anchors."""


@anchor.command("list")
@click.option("--store", default=None,
              help="anchor store root (default: $OPENEYES_ANCHOR_STORE or ~/.codex-home/anchors)")
@click.option("--app", default=None, help="app profile; omit to list every app")
@json_option
def anchor_list(store: str | None, app: str | None, as_json: bool) -> None:
    """List anchor entries from one or all app profiles."""
    from openeyes.backends import anchor as anchor_backend

    root = store or str(anchor_backend.default_store())
    try:
        entries = anchor_backend.list_anchors(root, app)
    except (anchor_backend.AnchorStoreError, ValueError) as exc:
        emit_error(f"could not read anchor store {root}: {exc}", code=4, store=root)
        return
    payload = {"ok": True, "store": root, "app": app,
               "count": len(entries), "anchors": entries}
    if as_json or wants_json():
        emit_json(payload)
        return
    render_table(
        ["app", "name", "score", "strength", "rect", "theme", "file"],
        [[item.get("app"), item.get("name"), item.get("score"),
          item.get("strength"), item.get("rect_window"), item.get("theme"),
          item.get("file")] for item in entries],
    )


@anchor.command("find")
@click.option("--window", "hwnd", type=int, default=0,
              help="hwnd to capture live; omit when using --image")
@click.option("--image", type=click.Path(exists=True, dir_okay=False), default=None,
              help="match a saved screenshot instead of a live window")
@click.option("--name", "anchor_name", required=True, help="anchor name in the manifest")
@click.option("--store", default=None)
@click.option("--app", default=None)
@click.option("--threshold", type=float, default=0.80, show_default=True)
@click.option("--min-score", type=float, default=None,
              help="raise the acceptance floor above --threshold")
@click.option("--weak-support", is_flag=True,
              help="accept a unique 0.80-0.92 hit as weak evidence")
@click.option("--check-frame", "check_frame", is_flag=True,
              help="require three consecutive frames to agree before matching")
@click.option("--scale-product", type=float, default=None,
              help="current system-scale x deviceScaleFactor x zoomLevel")
@click.option("--color-theme", default=None,
              help="prefer anchors captured with this color theme")
@json_option
def anchor_find(hwnd: int, image: str | None, anchor_name: str, store: str | None,
                app: str | None, threshold: float, min_score: float | None,
                weak_support: bool, check_frame: bool,
                scale_product: float | None, color_theme: str | None,
                as_json: bool) -> None:
    """Find an anchor in a live window or a saved screenshot. Read-only."""
    from openeyes.backends import anchor as anchor_backend
    from openeyes.core.anchors import AnchorUnavailable

    if not hwnd and not image:
        raise click.UsageError("anchor find needs --window or --image")
    if image and check_frame:
        raise click.UsageError(
            "--check-frame needs a live window; frame stability is not "
            "applicable to --image"
        )
    root = store or str(anchor_backend.default_store())
    try:
        if image:
            report = anchor_backend.find_anchor_in_image(
                image, root, anchor_name, app=app, threshold=threshold,
                min_score=min_score, weak_support=weak_support,
                scale_product=scale_product, color_theme=color_theme)
        else:
            report = anchor_backend.find_anchor(
                hwnd, root, anchor_name, app=app, threshold=threshold,
                min_score=min_score, weak_support=weak_support,
                check_frame=check_frame, scale_product=scale_product,
                color_theme=color_theme)
    except AnchorUnavailable as exc:
        emit_error(str(exc), code=4, hwnd=hwnd, anchor=anchor_name)
        return
    except Exception as exc:
        emit_error(f"could not find anchor {anchor_name!r}: {exc}", code=4,
                   hwnd=hwnd, anchor=anchor_name)
        return
    if not report.get("ok"):
        _anchor_payload_error(report, operation="find")
        return
    if as_json or wants_json():
        emit_json(report)
        return
    screen = (f" screen={report['screen_point']}"
              if report.get("screen_point") else "")
    frame = (" frame_stability=not-applicable-offline"
             if report.get("frame_stability") == "not-applicable-offline" else "")
    click.echo(
        f"{anchor_name}: score={report['score']:.3f} "
        f"strength={report['strength']} center={report['center']}{screen}{frame}"
    )


@anchor.command("probe")
@click.option("--window", "hwnd", type=int, default=0,
              help="hwnd to capture live; omit when using --image")
@click.option("--image", type=click.Path(exists=True, dir_okay=False), default=None,
              help="match a saved screenshot instead of a live window")
@click.option("--names", "names", required=True,
              help="comma-separated anchor names to match against one frame")
@click.option("--store", default=None)
@click.option("--app", default=None)
@click.option("--threshold", type=float, default=0.80, show_default=True)
@click.option("--min-score", type=float, default=None)
@click.option("--scale-product", type=float, default=None,
              help="current system-scale x deviceScaleFactor x zoomLevel")
@click.option("--color-theme", default=None)
@click.option("--no-auto-scale", "no_auto_scale", is_flag=True,
              help="do not use the window DPI as a scale-group hint")
@click.option("--roi-pad", "roi_pad", type=int, default=None,
              help="search only around the stored rect, plus this many pixels")
@json_option
def anchor_probe(hwnd: int, image: str | None, names: str, store: str | None,
                 app: str | None, threshold: float, min_score: float | None,
                 scale_product: float | None, color_theme: str | None,
                 roi_pad: int | None, no_auto_scale: bool,
                 as_json: bool) -> None:
    """Match several anchors against ONE frame and report the scene.

    A snapshot verb: it exits 0 when the frame was read, whatever the state
    is. Read ``matched`` / ``missing`` / ``ambiguous`` / ``unreadable``, or
    run ``anchor wait`` when a verdict is wanted.
    """
    from openeyes.backends import anchor as anchor_backend
    from openeyes.core.anchors import AnchorUnavailable

    if not hwnd and not image:
        raise click.UsageError("anchor probe needs --window or --image")
    wanted = [part.strip() for part in names.split(",") if part.strip()]
    if not wanted:
        raise click.UsageError("--names needs at least one anchor name")
    root = store or str(anchor_backend.default_store())
    try:
        if image:
            receipt = anchor_backend.probe_anchors_in_image(
                image, root, wanted, app=app, threshold=threshold,
                min_score=min_score, scale_product=scale_product,
                color_theme=color_theme, roi_pad=roi_pad)
        else:
            receipt = anchor_backend.probe_anchors(
                hwnd, root, wanted, app=app, threshold=threshold,
                min_score=min_score, scale_product=scale_product,
                color_theme=color_theme, auto_scale=not no_auto_scale,
                roi_pad=roi_pad)
    except AnchorUnavailable as exc:
        emit_error(str(exc), code=4, hwnd=hwnd, anchors=wanted)
        return
    except Exception as exc:
        emit_error(f"could not probe anchors {wanted}: {exc}", code=4,
                   hwnd=hwnd, anchors=wanted)
        return
    if not receipt.get("ok"):
        _anchor_payload_error(receipt, operation="probe")
        return
    if as_json or wants_json():
        emit_json(receipt)
        return
    frame = receipt.get("frame") or {}
    size = frame.get("size") or ["?", "?"]
    click.echo(
        f"frame {size[0]}x{size[1]} sha={frame.get('sha256')} "
        f"scale={receipt.get('scale_product')}({receipt.get('scale_source')}) "
        f"{len(receipt['matched'])} matched / {len(receipt['missing'])} missing"
    )
    for name in receipt["requested"]:
        state = receipt["state"].get(name) or {}
        if name in receipt["matched"]:
            verdict = "matched"
        elif name in receipt["ambiguous"]:
            verdict = "ambiguous"
        elif name in receipt["unreadable"]:
            verdict = f"unreadable({state.get('error_code')})"
        else:
            verdict = "missing"
        score = state.get("score")
        score_text = f" score={score:.3f}" if isinstance(score, (int, float)) else ""
        click.echo(
            f"  {name}: {verdict}{score_text} "
            f"center={state.get('center')} peaks={state.get('peaks')}"
        )


def _roi_frame_fraction(receipt: dict) -> float | None:
    """Share of the deciding frame the applied search rects cover.

    ``roi.applied`` only says a rect bound the search. Two captures of the
    same name stored far apart union to the whole frame, so the boolean can
    read as a saving that never happened. The union is taken here instead of
    in the receipt because no caller reads it: the CLI is the one place that
    prints a human summary of a poll.
    """
    last = receipt.get("last")
    last = last if isinstance(last, dict) else {}
    frame = last.get("frame")
    size = frame.get("size") if isinstance(frame, dict) else None
    if not isinstance(size, (list, tuple)) or len(size) != 2:
        return None
    try:
        width, height = int(size[0]), int(size[1])
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    roi = last.get("roi")
    roi = roi if isinstance(roi, dict) else {}
    summary = receipt.get("roi")
    applied = summary.get("applied") if isinstance(summary, dict) else None
    boxes: list[tuple[int, int, int, int]] = []
    for name in applied or []:
        entry = roi.get(str(name))
        region = entry.get("region") if isinstance(entry, dict) else None
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            continue
        try:
            x, y, box_w, box_h = (int(value) for value in region)
        except (TypeError, ValueError):
            continue
        if box_w > 0 and box_h > 0:
            boxes.append((x, y, x + box_w, y + box_h))
    if not boxes:
        return None
    edges = sorted({edge for box in boxes for edge in (box[0], box[2])})
    covered_px = 0
    for left, right in zip(edges, edges[1:], strict=False):
        if right <= left:
            continue
        spans = sorted((box[1], box[3]) for box in boxes
                       if box[0] <= left and box[2] >= right)
        top: int | None = None
        bottom = 0
        covered = 0
        for span_top, span_bottom in spans:
            if top is None or span_top > bottom:
                if top is not None:
                    covered += bottom - top
                top, bottom = span_top, span_bottom
            else:
                bottom = max(bottom, span_bottom)
        if top is not None:
            covered += bottom - top
        covered_px += covered * (right - left)
    return min(1.0, covered_px / float(width * height))


def _anchor_roi_text(receipt: dict) -> str | None:
    """One clause for a padded poll: what the pad narrowed, and to how much."""
    roi = receipt.get("roi")
    if not isinstance(roi, dict):
        return None
    applied = [str(name) for name in roi.get("applied") or []]
    widened = roi.get("widened")
    widened = int(widened) if isinstance(widened, (int, float)) else 0
    total = len(receipt.get("names") or []) or len(applied) + widened
    parts = [f"pad={roi.get('pad')}", f"applied={len(applied)}/{total}"]
    fraction = _roi_frame_fraction(receipt)
    if fraction is not None:
        parts.append(f"frame={fraction * 100:.1f}%")
    if widened:
        parts.append(f"widened={widened}")
        reasons = roi.get("reasons")
        detail = ",".join(f"{code}:{count}"
                          for code, count in sorted((reasons or {}).items()))
        if detail:
            parts.append(f"reasons={detail}")
    return "roi " + " ".join(parts)


@anchor.command("wait")
@click.option("--window", "hwnd", type=int, required=True)
@click.option("--names", "names", required=True,
              help="comma-separated anchor names to watch")
@click.option("--until", type=click.Choice(["present", "absent"]),
              default="present", show_default=True)
@click.option("--timeout", type=float, default=60.0, show_default=True)
@click.option("--interval", type=float, default=1.0, show_default=True)
@click.option("--store", default=None)
@click.option("--app", default=None)
@click.option("--threshold", type=float, default=0.80, show_default=True)
@click.option("--scale-product", type=float, default=None)
@click.option("--color-theme", default=None)
@click.option("--roi-pad", "roi_pad", type=int, default=None,
              help="poll only around the stored rect, plus this many pixels")
@json_option
def anchor_wait(hwnd: int, names: str, until: str, timeout: float,
                interval: float, store: str | None, app: str | None,
                threshold: float, scale_product: float | None,
                color_theme: str | None, roi_pad: int | None,
                as_json: bool) -> None:
    """Poll until the anchors are present (or absent). Exit 3 on timeout."""
    from openeyes.backends import anchor as anchor_backend
    from openeyes.core.anchors import AnchorUnavailable

    wanted = [part.strip() for part in names.split(",") if part.strip()]
    if not wanted:
        raise click.UsageError("--names needs at least one anchor name")
    root = store or str(anchor_backend.default_store())
    try:
        receipt = anchor_backend.wait_anchors(
            hwnd, root, wanted, until=until, timeout=timeout,
            interval=interval, app=app, threshold=threshold,
            scale_product=scale_product, color_theme=color_theme,
            roi_pad=roi_pad)
    except AnchorUnavailable as exc:
        emit_error(str(exc), code=4, hwnd=hwnd, anchors=wanted)
        return
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    except Exception as exc:
        emit_error(f"could not wait for anchors {wanted}: {exc}", code=4,
                   hwnd=hwnd, anchors=wanted)
        return
    if not receipt.get("ok"):
        _anchor_payload_error(receipt, operation="wait",
                              suffix=_anchor_roi_text(receipt))
        return
    if as_json or wants_json():
        emit_json(receipt)
        return
    line = (f"{','.join(wanted)} became {until} after "
            f"{receipt['elapsed_s']:g}s ({receipt['polls']} polls)")
    roi_text = _anchor_roi_text(receipt)
    click.echo(f"{line}; {roi_text}" if roi_text else line)


@anchor.command("capture")
@click.option("--window", "hwnd", type=int, required=True)
@click.option("--name", "anchor_name", required=True)
@click.option("--rect", "rect", required=True,
              help="window-relative crop x,y,w,h")
@click.option("--store", default=None)
@click.option("--app", required=True)
@click.option("--theme", default=None)
@click.option("--scale-product", type=float, default=None)
@click.option("--device-scale-factor", type=float, default=None)
@click.option("--zoom-level", type=float, default=None)
@click.option("--color-theme", default=None)
@click.option("--icon-theme", default=None)
@click.option("--layout-signature", default=None)
@click.option("--box-pad", "box_pad", type=int, default=0, show_default=True,
              help="context pixels the detector added on each side; trimmed off "
                   "at the control's flat border and recorded in the manifest")
@json_option
def anchor_capture(hwnd: int, anchor_name: str, rect: str, store: str | None,
                   app: str, theme: str | None, scale_product: float | None,
                   device_scale_factor: float | None, zoom_level: float | None,
                   color_theme: str | None, icon_theme: str | None,
                   layout_signature: str | None, box_pad: int,
                   as_json: bool) -> None:
    """Capture a crop, verify it against a second capture, and save it."""
    from openeyes.backends import anchor as anchor_backend
    from openeyes.core.anchors import AnchorUnavailable

    root = store or str(anchor_backend.default_store())
    try:
        report = anchor_backend.capture_anchor(
            hwnd, anchor_name, rect, root, app, theme=theme,
            scale_product=scale_product, device_scale_factor=device_scale_factor,
            zoom_level=zoom_level, color_theme=color_theme,
            icon_theme=icon_theme, layout_signature=layout_signature,
            box_pad=box_pad)
    except anchor_backend.FrameUnstableError as exc:
        emit_error(str(exc), code=5, hwnd=hwnd, anchor=anchor_name,
                   error_code=anchor_backend.ERROR_FRAME_UNSTABLE,
                   frame_stability=exc.stability)
        return
    except anchor_backend.AnchorVerificationError as exc:
        emit_error(str(exc), code=5, hwnd=hwnd, anchor=anchor_name,
                   error_code=anchor_backend.ERROR_ANCHOR_VERIFY_FAILED)
        return
    except (AnchorUnavailable, anchor_backend.AnchorStoreError,
            FileNotFoundError, OSError) as exc:
        emit_error(f"could not capture anchor {anchor_name!r}: {exc}", code=4,
                   hwnd=hwnd, anchor=anchor_name)
        return
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    if as_json or wants_json():
        emit_json(report)
        return
    click.echo(
        f"captured {report['app']}/{report['anchor']} "
        f"score={report['score']:.3f} -> {report['path']}"
    )


@anchor.command("click")
@click.option("--window", "hwnd", type=int, required=True)
@click.option("--name", "anchor_name", required=True)
@click.option("--store", default=None)
@click.option("--app", default=None)
@click.option("--threshold", type=float, default=0.80, show_default=True)
@click.option("--min-score", type=float, default=None)
@click.option("--weak-support", is_flag=True)
@click.option("--check-frame", "check_frame", is_flag=True,
              help="require stable frames before clicking")
@click.option("--scale-product", type=float, default=None)
@click.option("--color-theme", default=None)
@click.option("--button", type=click.Choice(["left", "right", "middle"]),
              default="left")
@click.option("--double", is_flag=True)
@click.option("--verify-residual/--no-verify-residual", "verify_residual",
              default=True, show_default=True,
              help="re-match the template on a fresh frame right before clicking; "
                   "an in-window overlay refuses the click as TARGET_OCCLUDED")
@click.option("--dry-run", "dry_run", is_flag=True,
              help="inspect and run the four safety checks without clicking (default)")
@click.option("--go", "go", is_flag=True, help="actually click after every check passes")
@json_option
def anchor_click(hwnd: int, anchor_name: str, store: str | None, app: str | None,
                threshold: float, min_score: float | None, weak_support: bool,
                check_frame: bool, scale_product: float | None,
                color_theme: str | None, button: str, double: bool,
                verify_residual: bool,
                dry_run: bool, go: bool,
                as_json: bool) -> None:
    """Click an anchor only after the foreground / window / occlusion gates."""
    from openeyes.backends import anchor as anchor_backend
    from openeyes.core.anchors import AnchorUnavailable

    root = store or str(anchor_backend.default_store())
    try:
        receipt = anchor_backend.click_anchor(
            hwnd, root, anchor_name, app=app, threshold=threshold,
            min_score=min_score, dry_run=not (go and not dry_run),
            weak_support=weak_support, check_frame=check_frame,
            scale_product=scale_product, color_theme=color_theme,
            button=button, double=double,
            verify_residual=verify_residual)
    except AnchorUnavailable as exc:
        emit_error(str(exc), code=4, hwnd=hwnd, anchor=anchor_name)
        return
    except Exception as exc:
        emit_error(f"could not click anchor {anchor_name!r}: {exc}", code=5,
                   hwnd=hwnd, anchor=anchor_name)
        return
    if not receipt.get("ok"):
        _anchor_payload_error(receipt, operation="click")
        return
    if as_json or wants_json():
        emit_json(receipt)
        return
    action = "would click" if receipt["dry_run"] else "clicked"
    click.echo(f"{action} {anchor_name} at {receipt['target']['screen_point']}")


# ----- capture --------------------------------------------------------------

@cli.command()
@click.option("--window", type=int, default=0, help="hwnd to capture (0 = full screen)")
@click.option("--out", required=True, help="output PNG path")
@click.option("--json", "as_json", is_flag=True, help="write metadata JSON next to image")
def capture(window: int, out: str, as_json: bool) -> None:
    """Capture a window or the full screen to PNG."""
    try:
        img = capture_window(window) if window else capture_screen()
    except Exception as exc:
        emit_error(
            f"could not capture hwnd={window}: {exc}",
            code=4, hwnd=window,
            hint="run `eyes windows list` to get a real hwnd",
        )
        return
    img.save(out, "PNG")
    click.echo(out)
    if as_json:
        meta = {"path": out, "window": window, "size": list(img.size)}
        with open(out + ".json", "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)


# ----- detect ---------------------------------------------------------------

@cli.command()
@click.option("--window", type=int, required=True)
@click.option("--restore", is_flag=True, help="call ShowWindow(SW_RESTORE) first (UWP)")
@click.option("--depth", type=int, default=30, show_default=True,
              help="how deep to walk the accessibility tree (a web "
                   "surface buries its DOM around depth 20)")
@click.option("--automation-id", default=None,
              help="keep only the control with this stable id")
@click.option("--name-contains")
@click.option("--control-type")
@click.option("--regex")
@click.option("--max", type=int, default=200)
@click.option("--pretty", is_flag=True)
@json_option
def detect(window: int, restore: bool, depth: int,
           name_contains: str | None, control_type: str | None, regex: str | None,
           automation_id: str | None, max: int, pretty: bool,
           as_json: bool) -> None:
    """Enumerate interactive elements in a window."""
    try:
        elems = detect_elements(window, restore=restore, max_depth=depth)
    except BaseException as e:
        emit_error(f"detect failed for hwnd={window}: {str(e) or repr(e)}",
                   code=4, hwnd=window)
        return
    elems = find_elements(elems, name_contains=name_contains,
                          control_type=control_type, regex=regex,
                          automation_id=automation_id)
    elems = elems[:max]
    if as_json or wants_json():
        emit_json({"ok": True, "hwnd": window, "count": len(elems),
                   "elements": [e.to_dict() for e in elems]})
        return
    if pretty:
        for e in elems:
            click.echo(
                f"[{e.control_type:>14}] ({e.center.x:>4},{e.center.y:>4}) "
                f"{e.bbox.w}x{e.bbox.h}  '{e.name}'"
            )
    else:
        emit_json([e.to_dict() for e in elems])


# ----- status ---------------------------------------------------------------

@cli.command()
@click.option("--window", type=int, required=True)
@click.option("--restore", is_flag=True)
@click.option("--max", type=int, default=30)
@json_option
def status(window: int, restore: bool, max: int, as_json: bool) -> None:
    """Quick snapshot of the most likely-interactive elements in a window.

    Useful for live debugging: shows buttons with names that contain any of
    known action verbs (Click, Reset, Reconnect, Secure, Submit, OK, Cancel,
    Save, etc.) plus their current center coordinates.
    """
    ACTION_VERBS = (
        "click", "reset", "reconnect", "secure", "submit", "ok", "cancel",
        "save", "apply", "close", "send", "open", "new", "delete", "remove",
        "add", "edit", "confirm", "back", "next", "continue", "finish",
        "yes", "no", "accept", "reject", "approve", "deny", "upgrade",
        "connect", "disconnect", "sign", "log", "upload", "download",
        "browse", "search", "find", "filter", "refresh", "reload",
    )
    try:
        elems = detect_elements(window, restore=restore)
    except Exception as exc:
        emit_error(f"status failed for hwnd={window}: {exc}", code=4,
                   hwnd=window)
        return
    seen = set()
    hits = []
    for e in elems:
        name_l = (e.name or "").lower()
        if not name_l or e.control_type != "Button":
            continue
        if not any(v in name_l for v in ACTION_VERBS):
            continue
        # dedupe by (name, center)
        key = (e.name, e.center.x, e.center.y)
        if key in seen:
            continue
        seen.add(key)
        hits.append(e)
        if len(hits) >= max:
            break
    if as_json or wants_json():
        emit_json({"ok": True, "hwnd": window, "total_elements": len(elems),
                   "count": len(hits),
                   "buttons": [{"name": e.name, "center": {"x": e.center.x,
                                                           "y": e.center.y},
                                "w": e.bbox.w, "h": e.bbox.h,
                                "automation_id": e.automation_id}
                               for e in hits]})
        return
    click.echo(f"[status] hwnd={window} total_elements={len(elems)}")
    if not hits:
        click.echo("  (no action-verb buttons found)")
        return
    render_table(["center", "size", "name", "automation_id"],
                 [[f"({e.center.x},{e.center.y})", f"{e.bbox.w}x{e.bbox.h}",
                   e.name, e.automation_id] for e in hits])


# ----- click ----------------------------------------------------------------

def _click_by_ladder(window: int, target: Element | None, desc: str,
                     method: str, budget: int, as_json: bool, *,
                     button: str = "left", double: bool = False,
                     return_to_origin: bool = False,
                     name_contains: str | None = None,
                     name_regex: str | None = None,
                     control_type: str | None = None,
                     verify: Any | None = None,
                     focus_titlebar: bool = False) -> None:
    """Deliver the click through the application, not the pointer.

    The ladder walks ``invoke -> message -> pixel``. The rungs that reach
    for the user's pointer are paid for from the disturbance budget: with
    no budget the action fails with a structured error instead of taking
    the mouse. A target that cannot be reached at all is a failure, never
    a quiet downgrade to something else.
    """
    from openeyes.agent.lease import InteractionLease
    from openeyes.agent.profile import FocusBudget
    from openeyes.core.selector import click_element

    if target is None:
        raise click.UsageError(
            f"--method {method} needs a selector target: --name-contains / "
            "--control-type / --regex")
    if not (target.automation_id or name_contains or name_regex
            or control_type or target.name):
        raise click.UsageError(
            f"--method {method} cannot address this target: it has neither a "
            "name nor an automation id")
    lease = InteractionLease()
    if not lease.acquire():
        emit_error(
            "another agent holds the physical input lease",
            code=5, hwnd=window, error_code="LEASE_TIMEOUT",
        )
        return
    origin_before = None
    restore_error = None
    action_error = None
    report = None
    try:
        if return_to_origin:
            import win32api
            try:
                origin_before = win32api.GetCursorPos()
            except Exception as exc:
                emit_error(
                    f"cannot read the original cursor position: {exc}",
                    code=4, hwnd=window,
                    error_code="OBSERVATION_UNAVAILABLE",
                )
                return
        report = click_element(
            window,
            automation_id=target.automation_id or None,
            name_contains=(
                None if target.automation_id or name_regex else name_contains),
            name_regex=None if target.automation_id else name_regex,
            control_type=control_type or target.control_type or None,
            method=method,
            dry_run=False,
            budget=FocusBudget(budget),
            button=button,
            double=double,
            expected=target,
            verify=verify,
            focus_titlebar=focus_titlebar,
            lease=lease,
            lease_held=True,
        )
    except Exception as exc:
        # Defer the report until after ``finally`` so a failed cursor restore
        # can be attached without masking the action's own outcome.
        action_error = exc
    finally:
        if origin_before is not None:
            import win32api
            try:
                moved = win32api.SetCursorPos(origin_before)
                if moved is False:
                    raise OSError("cursor restoration was refused")
                if tuple(win32api.GetCursorPos()) != tuple(origin_before):
                    raise OSError("cursor did not return to the saved point")
            except Exception as exc:
                restore_error = str(exc)
        lease.release()
    if action_error is not None:
        message = f"could not act on {desc}: {action_error}"
        if restore_error:
            message += f"; cursor restoration failed: {restore_error}"
        emit_error(message, code=4, hwnd=window,
                   cursor_restore_error=restore_error)
        return
    if not report.get("ok"):
        code = report.get("error_code")
        message = f"{report.get('error') or 'the action was refused'}"
        if restore_error:
            message += f"; cursor restoration failed: {restore_error}"
        emit_error(message
                   + (f" [{code}]" if code else ""),
                   code=5, hwnd=window, error_code=code,
                   method=report.get("method"),
                   cursor_restore_error=restore_error)
        return
    if as_json or wants_json():
        center = {"x": target.center.x, "y": target.center.y}
        fresh_center = report.get("local_center") or report.get("center")
        if isinstance(fresh_center, (tuple, list)) and len(fresh_center) == 2:
            center = {"x": int(fresh_center[0]), "y": int(fresh_center[1])}
        screen_point = None
        fresh_screen = report.get("screen_point")
        if isinstance(fresh_screen, (tuple, list)) and len(fresh_screen) == 2:
            screen_point = {"x": int(fresh_screen[0]),
                            "y": int(fresh_screen[1])}
        payload = {"ok": True, "clicked": True, "dry_run": False,
                   "center": center,
                   "description": desc, "target": target.to_dict(),
                   "method": report.get("method"),
                   "physical_input": bool(report.get("physical_input")),
                   "focus_stolen": bool(report.get("focus_stolen")),
                   "cursor_moved": bool(report.get("cursor_moved"))}
        if restore_error:
            payload["cursor_restore_error"] = restore_error
        if report.get("physical_input") and screen_point is not None:
            payload["screen_point"] = screen_point
        emit_json(payload)
        return
    click.echo(f"clicked {desc} ({report.get('method')})")
    if restore_error:
        click.echo(f"cursor restoration failed: {restore_error}", err=True)


def _window_origin(hwnd: int) -> tuple[int, int]:
    """The window's top-left corner in absolute screen pixels.

    The UIA and vision backends measure *inside* the window (``uia.py``
    subtracts the window origin while it walks the tree), while
    ``click_xy`` speaks absolute screen pixels. Reading the origin is the
    only way back across the gap, and it is read here - at the click -
    rather than cached from a capture that may be stale by now.
    """
    import win32gui
    left, top, _right, _bottom = win32gui.GetWindowRect(hwnd)
    return int(left), int(top)


def _guard_context(elems, limit: int = 500) -> str:
    """What the window says: the names of the elements the agent can see.

    This is observed content, and the trust gate treats it as text somebody
    else wrote. It comes from the tree the click already needed, so the gate
    costs nothing extra on a selector-based click.
    """
    names = []
    for el in elems:
        name = (el.name or "").strip()
        if name:
            names.append(name)
        if len(names) >= limit:
            break
    return "\n".join(names)


def _element_at_point(elems, x: int, y: int, hwnd: int):
    """The element under an absolute screen point, if the tree knows one.

    A click by coordinates still lands on something, and the gate needs to
    know what. The smallest element at the point wins - that is the one a
    person would call the control.
    """
    try:
        origin_x, origin_y = _window_origin(hwnd)
    except Exception:
        return None
    lx, ly = x - origin_x, y - origin_y
    best = None
    for el in elems:
        box = el.bbox
        if box.w <= 0 or box.h <= 0:
            continue
        if box.x <= lx <= box.x + box.w and box.y <= ly <= box.y + box.h:
            area = box.w * box.h
            if best is None or area < best[0]:
                best = (area, el)
    return best[1] if best else None

@cli.command("click")
@click.option("--window", type=int, default=0)
@click.option("--x", type=int,
              help="absolute screen X - not window-relative")
@click.option("--y", type=int,
              help="absolute screen Y - not window-relative")
@click.option("--name-contains")
@click.option("--control-type")
@click.option("--regex")
@click.option("--button", type=click.Choice(["left", "right", "middle"]), default="left")
@click.option("--double", is_flag=True)
@click.option("--return-to-origin", is_flag=True)
@click.option("--focus-titlebar", "focus_titlebar", is_flag=True,
              help="click title bar first to ensure window focus (UWP-safe). "
                   "Only applies to a physical click.")
@click.option("--method", "method",
              type=click.Choice(["auto", "invoke", "message", "pixel",
                                 "foreground"]),
              default="auto", show_default=True,
              help="how the click is delivered: auto (the default) walks the "
                   "ladder invoke -> message -> pixel and stops at the first "
                   "rung that works; invoke / message ask the application to "
                   "act, so the pointer never moves; pixel says the physical "
                   "click out loud; foreground takes the window to the front "
                   "first")
@click.option("--budget", "budget", type=int, default=0, show_default=True,
              help="how many times this run may take the foreground away from "
                   "you (0 = never, the default). The rungs that reach for "
                   "your pointer are paid for from it.")
@click.option("--dry-run", "dry_run", is_flag=True,
              help="print the plan and do not click (the default); "
                   "accepted so scripts can say it out loud")
@click.option("--go", "go", is_flag=True,
              help="actually click. Default is dry-run.")
@click.option("--intent", default=None,
              help="the user instruction that authorises this click; the "
                   "target has to be named in it")
@click.option("--allow-untrusted", is_flag=True,
              help="let the click through even when the content around the "
                   "target carries a prompt-injection shape (audited)")
@click.option("--no-guard", is_flag=True,
              help="do not run the trust gate for this click")
@json_option
def tap(window: int, x: int | None, y: int | None,
          name_contains: str | None, control_type: str | None, regex: str | None,
          button: str, double: bool, return_to_origin: bool,
          focus_titlebar: bool, method: str, budget: int, go: bool, dry_run: bool,
          intent: str | None, allow_untrusted: bool, no_guard: bool,
          as_json: bool) -> None:
    """Click by coordinates OR by element selector.

    By default the click is dry-run — only the resolved target is printed.
    Pass --go to actually click.

    Two coordinate spaces meet here, and they are not interchangeable:

    * ``--x/--y`` are **absolute screen pixels**. They are used verbatim
      and are never shifted by the window origin.
    * a selector click re-resolves the control live in its backend and
      reads a fresh rectangle before delivery. The initial tree snapshot
      is only used to pick the selector and run the trust gate.

    A selector pixel click reports ``center`` in the backend's historical
    shape, a fresh window-relative ``local_center`` in the CLI payload, and
    the absolute ``screen_point`` when physical input ran.

    ``--method`` says how the click reaches the application:

    * ``auto`` (default) - walk the ladder ``invoke -> message -> pixel``
      and stop at the first rung that works.
    * ``invoke`` - the application performs the click itself. The pointer
      never moves and the window need not be in the foreground.
    * ``message`` - a window message to the control. The pointer stays
      where it is.
    * ``pixel`` - a physical click at the element centre.
    * ``foreground`` - take the window to the front, then click.

    The rungs that reach for the user's pointer are paid for from
    ``--budget``: how many times this run may take the foreground away
    from you. The default is 0 - never - so a control with no semantic
    path fails with a structured error instead of taking your mouse. Pass
    ``--budget N`` to allow N such clicks, or ``--method pixel`` to ask
    for one explicitly.

    The JSON output always states what the click cost: ``method``,
    ``physical_input`` (the user's pointer was driven), ``cursor_moved``
    and ``focus_stolen`` (the focus was pulled onto the target).
    """
    go = go and not dry_run
    # Reject malformed raw coordinates and coordinate-only semantic clicks
    # before any UIA observation. Probing the tree for a click we will never
    # deliver is wasted work, and a stale observation can mislead the gate.
    raw = x is not None or y is not None
    if raw and (x is None or y is None):
        raise click.UsageError("--x and --y must be supplied together")
    if raw and not sys.platform.startswith("win"):
        emit_error(
            "absolute screen-coordinate clicks are not supported on this "
            "platform; use an accessible element selector",
            code=4, error_code="UNSUPPORTED_PLATFORM",
        )
        return
    if raw and method in ("invoke", "message", "foreground"):
        raise click.UsageError(
            f"--method {method} needs a selector target, not raw coordinates")
    target = None
    selector_target = False
    elems = []
    if x is not None and y is not None:
        cx, cy = x, y
        desc = f"@ ({cx},{cy})"
        if window and not no_guard:
            # A click by coordinates still lands on something: read the tree
            # so the gate knows what is there, and what the window says.
            try:
                elems = detect_elements(window, restore=False)
            except Exception as exc:
                emit_error(
                    f"could not inspect hwnd={window} before click: {exc}",
                    code=4, hwnd=window,
                    error_code="OBSERVATION_UNAVAILABLE",
                )
                return
            if not elems:
                emit_error(
                    f"the live UIA tree is empty for hwnd={window}",
                    code=4, hwnd=window,
                    error_code="OBSERVATION_UNAVAILABLE",
                )
                return
            target = _element_at_point(elems, cx, cy, window)
    elif name_contains or control_type or regex:
        if not window:
            raise click.UsageError("--window is required for selector-based click")
        try:
            elems = detect_elements(window, restore=True)
        except Exception as exc:
            emit_error(f"could not read the tree of hwnd={window}: {exc}",
                       code=4, hwnd=window)
            return
        matches = find_elements(elems, name_contains=name_contains,
                                control_type=control_type, regex=regex)
        if len(matches) != 1:
            from openeyes.agent.errors import TARGET_CHANGED
            emit_error(
                "selector must match exactly one element "
                f"name_contains={name_contains!r} "
                f"control_type={control_type!r} regex={regex!r} "
                f"in hwnd={window} (matches={len(matches)})",
                code=3, hwnd=window, error_code=TARGET_CHANGED,
            )
            return
        target = matches[0]
        if target.backend not in {"uia", "atspi"}:
            from openeyes.core.coords import UnknownCoordinateSpace
            emit_error(
                str(UnknownCoordinateSpace(
                    f"cannot safely click backend {target.backend!r}")),
                code=4, hwnd=window,
            )
            return
        selector_target = True
        cx, cy = target.center.x, target.center.y
        desc = (f"@ ({cx},{cy})  name={target.name!r} "
                f"control_type={target.control_type!r}")
    else:
        raise click.UsageError("need --x/--y OR --name-contains/--control-type/--regex")

    # The trust gate. The content around the target is untrusted, and the
    # click has to be the one the user asked for. A refusal is a refusal:
    # the action does not happen, and the caller is told why.
    decision = None
    if not no_guard:
        decision = authorize_action(
            action="click",
            target=target.name if target is not None else "",
            context=_guard_context(elems),
            intent=intent,
            allow_untrusted=allow_untrusted,
        )
        if (decision.blocked or decision.needs_approval) and go:
            emit_error(
                "the trust gate refused this click: "
                + "; ".join(decision.reasons),
                code=5, hwnd=window, error_code="TRUST_BLOCKED",
                trust=decision.to_dict(),
            )
            return

    if not go:
        if as_json or wants_json():
            emit_json({"ok": True, "clicked": False, "dry_run": True,
                       "center": {"x": cx, "y": cy}, "description": desc,
                       "target": target.to_dict() if target else None,
                       "method": method, "physical_input": False,
                       "focus_stolen": False, "cursor_moved": False,
                       "trust": decision.to_dict() if decision else None})
            return
        click.echo(f"[dry-run] would click {desc} ({method})")
        if decision is not None and (decision.blocked
                                     or decision.needs_approval):
            click.echo("[dry-run] the trust gate would refuse this click: "
                       + "; ".join(decision.reasons), err=True)
        return

    # A right click or a double click is a physical gesture: no semantic
    # path delivers one. A selector still has to be resolved live before
    # that gesture, because the initial tree is only a snapshot.
    semantic = method in ("invoke", "message", "foreground")
    if (not selector_target and semantic) or (
            method in ("invoke", "message")
            and (button != "left" or double)):
        raise click.UsageError(
            f"--method {method} cannot deliver this target as a {button} "
            f"{'double ' if double else ''}click")
    if selector_target:
        def verify_live(wrapper: Any) -> dict[str, Any]:
            checked = selector_guard(window, target, live=wrapper)
            if not checked.get("ok") or no_guard:
                return checked
            fresh = checked["target"]
            live_decision = authorize_action(
                action="click",
                target=fresh.name,
                context=_guard_context(checked["elements"]),
                intent=intent,
                allow_untrusted=allow_untrusted,
            )
            checked["trust"] = live_decision.to_dict()
            if live_decision.blocked or live_decision.needs_approval:
                checked.update(
                    ok=False,
                    error_code="TRUST_BLOCKED",
                    error="the fresh trust gate refused this click: "
                    + "; ".join(live_decision.reasons),
                )
            return checked

        if target.backend == "atspi":
            if method not in ("auto", "invoke") or button != "left" or double:
                raise click.UsageError(
                    "Linux AT-SPI selectors support a single left activation "
                    "with --method auto or invoke"
                )
            from openeyes.core.selector import click_element

            report = click_element(
                window,
                automation_id=target.automation_id or None,
                name_contains=None if target.automation_id else target.name,
                control_type=target.control_type or None,
                method=method,
                dry_run=False,
                button=button,
                double=double,
                expected=target,
                verify=verify_live,
            )
            if not report.get("ok"):
                emit_error(
                    report.get("error") or "the AT-SPI action was refused",
                    code=5,
                    hwnd=window,
                    error_code=report.get("error_code"),
                    method=report.get("method"),
                )
                return
            payload = {
                "ok": True,
                "clicked": True,
                "dry_run": False,
                "center": {"x": target.center.x, "y": target.center.y},
                "description": desc,
                "target": target.to_dict(),
                "method": report.get("method"),
                "physical_input": False,
                "focus_stolen": False,
                "cursor_moved": False,
                "trust": decision.to_dict() if decision else None,
            }
            if as_json or wants_json():
                emit_json(payload)
            else:
                click.echo(f"activated {desc} (AT-SPI)")
            return

        _click_by_ladder(
            window, target, desc, method, budget, as_json,
            button=button, double=double,
            return_to_origin=return_to_origin,
            name_contains=name_contains, name_regex=regex,
            control_type=control_type, verify=verify_live,
            focus_titlebar=focus_titlebar)
        return

    # --x/--y is already absolute. Selector clicks returned above through
    # the live backend, which owns their window/viewport conversion.
    click_x, click_y = cx, cy
    from openeyes.agent.lease import InteractionLease
    lease = InteractionLease()
    if not lease.acquire():
        emit_error(
            "another agent holds the physical input lease",
            code=5, hwnd=window, error_code="LEASE_TIMEOUT",
        )
        return
    origin = None
    restore_error = None
    failure_message = None
    failure_code = None
    delivered = None
    foreground_before = foreground_window()
    try:
        if return_to_origin:
            import win32api
            try:
                origin = win32api.GetCursorPos()
            except Exception as exc:
                failure_message = (
                    f"cannot read the original cursor position: {exc}")
                failure_code = "OBSERVATION_UNAVAILABLE"
        if failure_message is None and focus_titlebar and window:
            from openeyes.actuators.win32 import focus_window
            try:
                focused = focus_window(window)
            except Exception as exc:
                failure_message = (
                    f"could not take the foreground: {exc}; click not sent")
                failure_code = "BACKGROUND_UNAVAILABLE"
            else:
                if not focused:
                    failure_message = (
                        "target window is not foreground; click not sent")
                    failure_code = "BACKGROUND_UNAVAILABLE"

        guard_error: dict[str, str] = {}

        def before_press() -> bool:
            if not window:
                return True
            if foreground_window() != window:
                guard_error.update(
                    error_code="BACKGROUND_UNAVAILABLE",
                    error="target lost foreground before button press",
                )
                return False
            from openeyes.backends.uia import _point_owned_by_window
            if not _point_owned_by_window(window, click_x, click_y):
                guard_error.update(
                    error_code="BACKGROUND_UNAVAILABLE",
                    error="click point is covered by another window",
                )
                return False
            return True

        if failure_message is None:
            try:
                delivered = click_xy(
                    click_x, click_y, button=button, double=double,
                    before_press=before_press,
                )
            except Exception as exc:
                failure_message = (
                    f"click delivery raised after an attempt: {exc}")
                failure_code = INPUT_UNCONFIRMED
    except Exception as exc:
        failure_message = f"click delivery raised after an attempt: {exc}"
        failure_code = INPUT_UNCONFIRMED
    finally:
        if origin is not None:
            import win32api
            try:
                win32api.SetCursorPos(origin)
                if tuple(win32api.GetCursorPos()) != tuple(origin):
                    raise OSError("cursor did not return to the saved point")
            except Exception as exc:
                restore_error = str(exc)
        lease.release()
    if failure_message is not None:
        if restore_error:
            failure_message += (
                f"; cursor restoration failed: {restore_error}")
        emit_error(
            failure_message,
            code=5 if failure_code == INPUT_UNCONFIRMED else 4,
            hwnd=window,
            error_code=failure_code,
            cursor_restore_error=restore_error,
        )
        return
    if delivered is False:
        message = guard_error.get("error") or (
            f"pointer did not land at ({click_x}, {click_y}); "
            "no button event was sent")
        if restore_error:
            message += f"; cursor restoration failed: {restore_error}"
        emit_error(
            message, code=5, hwnd=window,
            error_code=guard_error.get("error_code", INPUT_UNAVAILABLE),
            cursor_restore_error=restore_error,
        )
        return
    # The focus was stolen when it came onto the target from somewhere else.
    focus_stolen = bool(window) and foreground_before != window \
        and foreground_window() == window
    if as_json or wants_json():
        emit_json({"ok": True, "clicked": True, "dry_run": False,
                   "center": {"x": cx, "y": cy},
                   "screen_point": {"x": click_x, "y": click_y},
                   "description": desc,
                   "target": target.to_dict() if target else None,
                   "method": "pixel", "physical_input": True,
                   "focus_stolen": focus_stolen, "cursor_moved": True,
                   "cursor_restore_error": restore_error})
        return
    click.echo(f"clicked {desc} at screen ({click_x},{click_y})")
    if restore_error:
        click.echo(f"cursor restoration failed: {restore_error}", err=True)


# ----- grid -----------------------------------------------------------------

@cli.command()
@click.option("--window", type=int, required=True)
@click.option("--row", type=int, required=True, help="1-based row index")
@click.option("--col", type=int, required=True, help="1-based column index")
@click.option("--rows", type=int, default=3, help="number of rows (default 3)")
@click.option("--cols", type=int, default=3, help="number of columns (default 3)")
@click.option("--dry-run/--go", default=True)
def grid(window: int, row: int, col: int, rows: int, cols: int, dry_run: bool) -> None:
    """Click the center of a grid cell overlaid on the window (Vimium-style)."""
    import win32gui
    left, top, right, bottom = win32gui.GetWindowRect(window)
    cell_w = (right - left) / cols
    cell_h = (bottom - top) / rows
    cx = int(left + (col - 0.5) * cell_w)
    cy = int(top + (row - 0.5) * cell_h)
    if dry_run:
        click.echo(f"[dry-run] grid ({row},{col}) of {rows}x{cols} @ ({cx},{cy})")
        return
    click_xy(cx, cy)
    click.echo(f"clicked grid ({row},{col}) @ ({cx},{cy})")


# ----- hotkey / type --------------------------------------------------------

@cli.command()
@click.option("--combo", required=True, help="e.g. ctrl+a, alt+F4")
@json_option
def hotkey(combo: str, as_json: bool) -> None:
    """Press a hotkey chord, e.g. eyes hotkey --combo ctrl+a."""
    keys = [k.strip() for k in combo.split("+") if k.strip()]
    send_hotkey(*keys)
    if as_json:
        emit_json({"ok": True, "combo": combo})
        return
    click.echo(f"sent hotkey {combo}")


@cli.command()
@click.option("--text", required=True)
@click.option("--interval", type=float, default=0.0)
@click.option("--source-text", default=None,
              help="the user text that authorises --text; --text has to occur "
                   "in it (agent safety guard)")
@json_option
def type(text: str, interval: float, source_text: str | None,
        as_json: bool) -> None:
    """Type a literal string."""
    from openeyes.core.safety import TextEntryValidationError, authorize_typed_text
    try:
        authorize_typed_text(text, source_text)
    except TextEntryValidationError as exc:
        emit_error(str(exc), code=5, error_code="TEXT_NOT_AUTHORIZED")
        return
    try:
        type_text(text, interval=interval)
    except ValueError as exc:
        emit_error(str(exc), code=4,
                   hint="the target may refuse synthetic input; try clipboard paste")
        return
    if as_json:
        emit_json({"ok": True, "typed_chars": len(text)})
        return
    click.echo(f"typed {len(text)} chars")


# ----- browser (CDP) -------------------------------------------------------

@cli.group()
def record() -> None:
    """Inspect, replay and export recorded trajectories."""


def _activation_note(entry: dict) -> str | None:
    """One line naming a window that refused focus, or ``None``.

    A failed activation is the whole reason a step was not delivered, so the
    terminal has to name the window: the status line only says "not activated"
    and the operator cannot tell which hwnd to un-minimise. A successful
    activation needs no line - the step's own status already carries it.
    """
    activation = entry.get("activation")
    if not isinstance(activation, dict) or activation.get("ok"):
        return None
    hwnd = activation.get("hwnd")
    error = activation.get("error") or activation.get("error_code") or ""
    note = f"  activate hwnd={hwnd if hwnd is not None else '?'} ok=False"
    return f"{note} {error}".rstrip()


@record.command("replay")
@click.argument("trajectory_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--live", is_flag=True,
              help="send real input and judge each step (default: plan only)")
@click.option("--activate", is_flag=True,
              help="with --live: bring each step's window to the foreground first")
@click.option("--json", "as_json", is_flag=True, help="emit the replay report as JSON")
def record_replay(trajectory_path: str, live: bool, activate: bool,
                  as_json: bool) -> None:
    """Preview replay actions, or replay them for real with --live.

    Without --live nothing is sent: the report only holds the planned calls
    and every step is 'planned'. With --live the steps are delivered to the
    desktop and each one is judged 'verified' / 'unverified' / 'failed'.
    'sent' in the report means delivered - it is not proof of effect, so a
    live step with no recorded expectation stays 'unverified'.

    Real input goes to whatever window is in front, so a replay against a
    background target delivers the click to the wrong place and honestly
    reports 'failed'. ``--activate`` focuses each step's window first (opt-in:
    it steals focus and un-minimises); when focus cannot be taken the step is
    not delivered at all and says so, with an ``activate hwnd=... ok=False``
    line naming the window that refused. ``--activate`` without ``--live`` is
    ignored: a dry run sends nothing, so there is nothing to focus.

    The text tail separates delivery from effect: the status line labels
    ``unverified`` as delivered-but-unproven, and a ``delivery:`` line gives
    delivered / not delivered (plus how many activations were refused), so a
    step that never reached the desktop is not read as one that ran and did
    nothing.

    The exit code is 0 when no step failed, 1 when any step failed. A bad
    invocation (missing file, unknown option) still exits 2 through click.
    """
    from openeyes.record import Trajectory
    from openeyes.record.replayer import STATUS_FAILED, Replayer

    trajectory = Trajectory.load(trajectory_path)
    report = Replayer(dry_run=not live, activate=activate and live).replay(trajectory)
    counts = report.counts()

    if as_json:
        _safe_echo(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    elif not live:
        # Unchanged dry-run rendering: a plan, no claims about effect.
        _safe_echo(f"[dry-run] trajectory {trajectory.name} ({trajectory.id[:8]})")
        for item in report.actions:
            plan = item["plan"]
            detail = plan.get("selector") or plan.get("combo") or plan.get("text") or ""
            _safe_echo(f"{item['index']}: {plan['kind']} {detail}".rstrip())
        _safe_echo(
            f"{len(report.actions)} planned, {len(report.skipped)} skipped, "
            f"{len(report.errors)} errors"
        )
    else:
        _safe_echo(f"[live] trajectory {trajectory.name} ({trajectory.id[:8]})")
        for item in report.actions:
            _safe_echo(
                f"{item['index']}: {item['status']} {item.get('reason') or ''}".rstrip()
            )
            note = _activation_note(item)
            if note:
                _safe_echo(note)
        for item in report.skipped:
            _safe_echo(f"{item['index']}: skipped {item.get('reason') or ''}".rstrip())
        _safe_echo(
            f"{counts['verified']} verified / "
            f"{counts['unverified']} delivered, effect unverified / "
            f"{counts[STATUS_FAILED]} failed"
        )
        # `failed` mixes "sent but the effect did not show" with "never sent",
        # so the tail states the delivery side on its own line rather than
        # leaving a refused window to look like a step that ran and did nothing.
        delivery = report.delivery()
        refused = delivery["refused_activation"] or 0
        _safe_echo(
            f"delivery: {delivery['delivered']} delivered / "
            f"{delivery['not_delivered']} not delivered"
            + (f" ({refused} activation refused)" if refused else "")
        )

    if counts[STATUS_FAILED]:
        # Loud on stderr, parseable JSON still only on stdout.
        _safe_echo(
            f"error: {counts[STATUS_FAILED]} of {len(report.actions)} steps failed",
            err=True,
        )
        sys.exit(1)


@record.command("export")
@click.argument("trajectory_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--skill-dir", "skill_dir", required=True, type=click.Path(file_okay=False),
              help="directory that receives SKILL.md and trajectory.jsonl")
@click.option("--description", default="",
              help="one-line description for the skill front-matter")
@click.option("--force", is_flag=True,
              help="overwrite SKILL.md and trajectory.jsonl in a non-empty directory")
@json_option
def record_export(trajectory_path: str, skill_dir: str, description: str,
                  force: bool, as_json: bool) -> None:
    """Package a recording as a loadable skill directory.

    Writes <skill_dir>/SKILL.md (from to_codex_skill) and copies the source
    trajectory byte-for-byte to <skill_dir>/trajectory.jsonl. Replay of the
    exported folder is a dry-run: `eyes record replay ... --json` plans the
    steps and never sends input.
    """
    from openeyes.record.export.skill_package import SkillExportError, export_skill_dir

    try:
        export = export_skill_dir(
            trajectory_path, skill_dir, description=description, force=force,
        )
    except SkillExportError as exc:
        emit_error(str(exc), code=2,
                   hint="pass --force to overwrite the two exported files")
        return

    if as_json:
        emit_json(export.to_dict())
        return

    click.echo(f"skill {export.name} -> {export.skill_md}")
    click.echo(f"trajectory {export.trajectory} ({export.steps} steps)")
    click.echo(f'[dry-run] eyes record replay "{export.trajectory}" --json')


@cli.group()
def browser() -> None:
    """Drive a browser over CDP (Edge / Chrome) or Firefox Remote Agent (BiDi).

    Subcommands:

    \b
        eyes browser launch  --url <url>
        eyes browser tabs
        eyes browser scan    [--pretty]
        eyes browser click   --hint <a|aa> ...
        eyes browser type    --text <str>
        eyes browser exec    --code <js> | --file <path>
        eyes browser shot    --out <png>

    Defaults are dry-run unless ``--go`` is passed.
    """


def _protocol_option(func):
    """Add the --protocol switch shared by every browser subcommand."""
    return click.option(
        "--protocol", type=click.Choice(["cdp", "bidi"]), default="cdp",
        show_default=True,
        help="cdp = Chromium/Edge DevTools; bidi = Firefox Remote Agent",
    )(func)


def _host_header_option(func):
    """Add the optional HTTP Host override used by forwarded Firefox."""
    return click.option(
        "--host-header", default=None,
        help="BiDi HTTP Host header (for SSH forwarding, e.g. localhost:9222)",
    )(func)


def _browser_connection_options(protocol: str,
                                host_header: str | None) -> dict[str, str]:
    if protocol == "bidi" and host_header:
        return {"host_header": host_header}
    return {}


def _backend(protocol: str):
    """Resolve a browser protocol name to its backend module."""
    from openeyes.backends import browser as browser_api
    return browser_api.backend_for(protocol)


@browser.command("launch")
@click.option("--url", default="about:blank", show_default=True)
@click.option("--port", type=int, default=9222, show_default=True)
@click.option("--profile-dir", default=None,
              help="reuse a temp profile dir to keep cookies across launches")
@click.option("--seed/--no-seed", default=True,
              help="copy session slices from live Edge profile (Default)")
@click.option("--headless", is_flag=True)
@click.option("--backend", type=click.Choice(["edge", "lightpanda"]),
              default="edge", show_default=True,
              help="edge = real Edge (default, persistent cookies); "
                   "lightpanda = WSL2 + Docker lightpanda/browser:nightly "
                   "(~123 MB RAM, no persistent profile, no screenshot).")
def browser_launch(url: str, port: int, profile_dir: str | None,
                   seed: bool, headless: bool, backend: str) -> None:
    """Launch a Chromium-family browser with --remote-debugging-port=PORT."""
    if backend == "lightpanda":
        from openeyes.backends import lightpanda as browser_backend
        info = browser_backend.launch_lightpanda(port=port, url=url)
        click.echo(json.dumps(info, ensure_ascii=False, indent=2))
        return
    from openeyes.backends import cdp as browser_backend
    prof = browser_backend.Path(profile_dir) if profile_dir else None
    info = browser_backend.launch_edge(
        port=port, url=url, profile_dir=prof, seed=seed, headless=headless,
    )
    click.echo(json.dumps(info, ensure_ascii=False, indent=2))


@browser.command("tabs")
@click.option("--port", type=int, default=9222, show_default=True)
@_protocol_option
@_host_header_option
@json_option
def browser_tabs(port: int, protocol: str, host_header: str | None,
                 as_json: bool) -> None:
    """List page targets on the configured port (CDP or Firefox BiDi)."""
    browser_backend = _backend(protocol)
    try:
        pages = browser_backend.list_tabs(
            port, **_browser_connection_options(protocol, host_header))
    except Exception as e:
        emit_error(f"failed to reach :{port}: {e}", code=4, port=port)
        return
    short = [{"id": p.get("id"), "title": p.get("title"),
              "url": p.get("url"), "type": p.get("type")} for p in pages]
    if as_json or wants_json():
        emit_json({"ok": True, "port": port, "count": len(short),
                   "tabs": short})
        return
    if not short:
        click.echo("  (no page target)")
        return
    render_table(["id", "type", "title", "url"],
                 [[t["id"], t["type"], t["title"], t["url"]] for t in short])


@browser.command("scan")
@click.option("--port", type=int, default=9222, show_default=True)
@_protocol_option
@_host_header_option
@click.option("--url", default=None, help="navigate first (default: skip)")
@click.option("--url-contains", default=None)
@click.option("--name-contains")
@click.option("--control-type")
@click.option("--regex")
@click.option("--max", type=int, default=200)
@click.option("--pretty", is_flag=True)
@click.option("--no-hints", is_flag=True,
              help="skip letter-hint assignment (faster, no annotations)")
def browser_scan(port: int, protocol: str, host_header: str | None,
                  url: str | None, url_contains: str | None,
                  name_contains: str | None, control_type: str | None,
                  regex: str | None, max: int, pretty: bool,
                  no_hints: bool) -> None:
    """DOM probe the active page; return interactive elements as JSON."""
    browser_backend = _backend(protocol)
    from openeyes.core.hints import assign_hints
    from openeyes.core.selector import find_elements
    conn = browser_backend.connect(
        port=port, url_contains=url_contains,
        **_browser_connection_options(protocol, host_header),
    )
    if url:
        conn.navigate(url)
        time.sleep(0.6)
    elems = browser_backend.scan_dom(conn)
    if not no_hints:
        assign_hints(elems)
    elems = find_elements(elems, name_contains=name_contains,
                           control_type=control_type, regex=regex)
    elems = elems[:max]
    if pretty:
        page = conn.current_url() or "(no url)"
        title = conn.page_title() or "(untitled)"
        click.echo(f"# {title}  <{page}>  [{len(elems)} interactive]")
        for e in elems:
            tag = f"[{e.hint}]" if e.hint else "     "
            click.echo(
                f"  {tag} [{e.control_type:>12}] "
                f"({e.center.x:>4},{e.center.y:>4}) "
                f"{e.bbox.w}x{e.bbox.h}  {e.name!r}"
            )
    else:
        click.echo(json.dumps([e.to_dict() for e in elems],
                               ensure_ascii=False, indent=2))


def _resolve_browser_target(conn, port: int, protocol: str,
                              host_header: str | None, hint: str | None,
                              idx: int | None, name_contains: str | None,
                              control_type: str | None,
                              url_contains: str | None):
    """Pick one element out of a fresh DOM scan (click/type entry-point)."""
    browser_backend = _backend(protocol)
    from openeyes.core.hints import assign_hints, find_by_hint
    from openeyes.core.selector import find_elements
    if not (hint or idx is not None or name_contains or control_type):
        # A call that names no target is a malformed call, and it used to
        # fall back to the first element the scan returned - so a malformed
        # call still clicked something. The native click refuses the same
        # way, and the MCP surface has no such fallback either.
        raise click.UsageError(
            "need --hint/--idx/--name-contains/--control-type "
            "to say which element to click")
    if conn is None:
        conn = browser_backend.connect(
            port=port, url_contains=url_contains,
            **_browser_connection_options(protocol, host_header),
        )
    elems = browser_backend.scan_dom(conn)
    assign_hints(elems)
    elems = find_elements(elems, name_contains=name_contains,
                           control_type=control_type)
    if not elems:
        raise click.UsageError("no matching element")
    chosen = None
    if hint:
        chosen = find_by_hint(elems, hint)
        if not chosen:
            raise click.UsageError(f"no element with hint {hint!r}")
    elif idx is not None:
        if idx < 0 or idx >= len(elems):
            raise click.UsageError(
                f"--idx {idx} out of range (0..{len(elems) - 1})")
        chosen = elems[idx]
    else:
        chosen = elems[0]
    return chosen, conn


def _click_fields(report: dict) -> dict:
    """The click's own report: which way it went, and why.

    A click that was made on the element itself - because something was
    covering the point - is not the same thing as a click through the
    pointer, and the caller has to be able to tell the two apart.
    """
    out = {}
    if report.get("method"):
        out["method"] = report["method"]
    if report.get("covered_by"):
        out["covered_by"] = report["covered_by"]
    if report.get("reason"):
        out["note"] = report["reason"]
    return out


def _click_note(report: dict) -> str:
    """The same report, in one line for a human."""
    if not report.get("covered_by"):
        return ""
    return (f" (the element itself - the point was covered by "
            f"{report['covered_by']})")

@browser.command("click")
@click.option("--port", type=int, default=9222, show_default=True)
@_protocol_option
@_host_header_option
@click.option("--hint", default=None,
              help="Vimium-style letter (a, s, .. zz, aaa ..)")
@click.option("--idx", type=int, default=None,
              help="0-based index into the scan-ordered list")
@click.option("--name-contains", default=None)
@click.option("--control-type", default=None)
@click.option("--url-contains", default=None)
@click.option("--go", "go", is_flag=True, help="actually click")
@click.option("--intent", default=None,
              help="the user instruction that authorises this click; the "
                   "target has to be named in it")
@click.option("--allow-untrusted", is_flag=True,
              help="let the click through even when the content around the "
                   "target carries a prompt-injection shape (audited)")
@click.option("--no-guard", is_flag=True,
              help="do not run the trust gate for this click")
@json_option
def browser_click(port: int, protocol: str, host_header: str | None,
                   hint: str | None, idx: int | None, name_contains: str | None,
                   control_type: str | None, url_contains: str | None,
                   go: bool, intent: str | None, allow_untrusted: bool,
                   no_guard: bool, as_json: bool) -> None:
    """Click a single element resolved by hint/idx/name-contains."""
    browser_backend = _backend(protocol)
    try:
        chosen, conn = _resolve_browser_target(
            None, port, protocol, host_header, hint, idx, name_contains,
            control_type, url_contains)
    except Exception as exc:
        emit_error(f"could not resolve a browser target on port {port}: {exc}",
                   code=4, port=port)
        return
    desc = (f"[{protocol}] '{chosen.name}' ({chosen.control_type}) "
            f"center=({chosen.center.x},{chosen.center.y})")
    # The trust gate reads the page around the target: an injection hides
    # next to the button it wants clicked, and often not on it.
    context = browser_backend.context_around(conn, chosen) or {}
    decision = None
    if not no_guard:
        decision = authorize_action(
            action="click",
            target=chosen.name,
            context="\n".join([context.get("visible", ""),
                               context.get("raw", "")]),
            markup=context.get("html", ""),
            intent=intent,
            allow_untrusted=allow_untrusted,
        )
        if (decision.blocked or decision.needs_approval) and go:
            emit_error(
                "the trust gate refused this click: "
                + "; ".join(decision.reasons),
                code=5, port=port, error_code="TRUST_BLOCKED",
                trust=decision.to_dict(),
            )
            return
    if not go:
        if as_json or wants_json():
            emit_json({"ok": True, "clicked": False, "dry_run": True,
                       "center": {"x": chosen.center.x, "y": chosen.center.y},
                       "description": desc,
                       "target": chosen.to_dict(),
                       "trust": decision.to_dict() if decision else None})
            return
        click.echo(f"[dry-run] would click {desc}")
        if decision is not None and (decision.blocked
                                     or decision.needs_approval):
            click.echo("[dry-run] the trust gate would refuse this click: "
                       + "; ".join(decision.reasons), err=True)
        return
    report = browser_backend.click_center(conn, chosen) or {}
    if as_json or wants_json():
        emit_json({"ok": True, "clicked": True, "dry_run": False,
                   "center": {"x": chosen.center.x, "y": chosen.center.y},
                   "description": desc, "target": chosen.to_dict(),
                   **_click_fields(report)})
        return
    click.echo(f"clicked {desc}" + _click_note(report))


@browser.command("type")
@click.option("--port", type=int, default=9222, show_default=True)
@_protocol_option
@_host_header_option
@click.option("--text", required=True)
@click.option("--hint", default=None)
@click.option("--idx", type=int, default=None)
@click.option("--name-contains", default=None)
@click.option("--control-type", default=None)
@click.option("--enter/--no-enter", default=False,
              help="press Enter after typing")
@click.option("--source-text", default=None,
              help="user text that authorizes --text (agent safety guard)")
@click.option("--url-contains", default=None)
def browser_type(port: int, protocol: str, host_header: str | None,
                  text: str, hint: str | None, idx: int | None,
                  name_contains: str | None,
                  control_type: str | None, enter: bool, source_text: str | None,
                  url_contains: str | None) -> None:
    """Type text into a focused element (or specify target by hint/idx)."""
    browser_backend = _backend(protocol)
    from openeyes.core.safety import validate_text_entry
    chosen = None
    if hint or idx is not None or name_contains or control_type:
        chosen, conn = _resolve_browser_target(
            None, port, protocol, host_header, hint, idx, name_contains,
            control_type, url_contains)
    else:
        conn = browser_backend.connect(
            port=port, url_contains=url_contains,
            **_browser_connection_options(protocol, host_header),
        )
    if chosen is not None:
        validate_text_entry(text, chosen, source_text=source_text)
    else:
        focused = next(
            (e for e in browser_backend.scan_dom(conn) if e.state.focused),
            None,
        )
        validate_text_entry(text, focused, source_text=source_text)
    browser_backend.type_text(conn, text, element=chosen, press_enter=enter)
    desc = (f"typed {len(text)} chars"
            + (f" into {chosen.name!r}" if chosen else " (focused field)")
            + (" + Enter" if enter else ""))
    click.echo(desc)


def _read_page_code(code: str | None, code_file: str | None) -> str:
    """Return the page JavaScript to run, from --code or --file."""
    if bool(code) == bool(code_file):
        raise ValueError("give exactly one of --code or --file")
    if code_file:
        path = Path(code_file)
        if not path.is_file():
            raise ValueError(f"no such file: {code_file}")
        source = path.read_text(encoding="utf-8-sig")
    else:
        source = code or ""
    if not source.strip():
        raise ValueError("the page JavaScript is empty")
    return source


@browser.command("exec")
@click.option("--port", type=int, default=9222, show_default=True)
@_protocol_option
@_host_header_option
@click.option("--code", default=None,
              help="JavaScript to run inside the page")
@click.option("--file", "code_file", default=None,
              type=click.Path(exists=True, dir_okay=False),
              help="read the JavaScript from a file")
@click.option("--url-contains", default=None,
              help="only run on a page whose URL contains this")
@click.option("--await-promise/--no-await-promise", default=False,
              help="await a promise the code returns")
@click.option("--timeout", type=float, default=20.0, show_default=True,
              help="seconds to wait for the page to answer")
@click.option("--go", "go", is_flag=True, help="actually run the code")
@json_option
def browser_exec(port: int, protocol: str, host_header: str | None,
                 code: str | None, code_file: str | None,
                 url_contains: str | None, await_promise: bool,
                 timeout: float, go: bool, as_json: bool) -> None:
    """Run page JavaScript and return its value.

    The code-first escape hatch: the caller writes the code, so a loop,
    a condition or an unmodelled widget is still expressible.  A dry-run
    reports the payload without touching the browser - it connects only
    when --url-contains has to be resolved, and fails closed then.
    --go runs the code and returns the value.
    """
    try:
        source = _read_page_code(code, code_file)
    except ValueError as exc:
        emit_error(str(exc), code=2)
        return
    digest = hashlib.sha1(source.encode("utf-8")).hexdigest()
    preview = " ".join(source.split())[:200]
    browser_backend = _backend(protocol)
    conn = None
    target_url = ""
    if go or url_contains:
        try:
            conn = browser_backend.connect(
                port=port, url_contains=url_contains,
                **_browser_connection_options(protocol, host_header),
            )
        except Exception as exc:
            emit_error(f"could not reach a browser page on port {port}: {exc}",
                       code=4, port=port)
            return
        try:
            target_url = conn.current_url()
        except Exception:
            target_url = ""
    receipt = {"ok": True, "protocol": protocol,
               "target_url": target_url,
               "code_chars": len(source), "code_sha1": digest,
               "preview": preview}
    try:
        if not go:
            receipt.update({"executed": False, "dry_run": True,
                            "would_execute": True})
            if as_json or wants_json():
                emit_json(receipt)
                return
            click.echo(f"[dry-run] would run {len(source)} chars of page "
                       f"JavaScript (sha1 {digest[:12]})")
            return
        try:
            value = browser_backend.exec_js(
                conn, source, await_promise=await_promise,
                timeout=timeout)
        except Exception as exc:
            emit_error(f"page JavaScript failed: {exc}", code=1,
                       code_sha1=digest, target_url=target_url)
            return
        receipt.update({"executed": True, "dry_run": False,
                        "result": value})
        if as_json or wants_json():
            emit_json(receipt)
            return
        click.echo(f"ran {len(source)} chars -> {preview}")
    finally:
        close = getattr(conn, "close", None)
        if close:
            close()


@browser.command("shot")
@click.option("--port", type=int, default=9222, show_default=True)
@_protocol_option
@_host_header_option
@click.option("--out", required=True, help="output PNG path")
def browser_shot(port: int, protocol: str, host_header: str | None,
                out: str) -> None:
    """Capture the page viewport as PNG."""
    browser_backend = _backend(protocol)
    conn = browser_backend.connect(
        port=port, **_browser_connection_options(protocol, host_header),
    )
    p = browser_backend.screenshot(conn, out)
    click.echo(p)


# ----- vision ---------------------------------------------------------------

@cli.command("vision")
@click.option("--detections", required=True,
              help="OmniParser-style detection JSON to convert into elements")
@click.option("--origin-x", type=int, default=0, show_default=True,
              help="window top-left inside the image, X (subtracted; pass the "
                   "window origin for a whole-screen capture)")
@click.option("--origin-y", type=int, default=0, show_default=True,
              help="window top-left inside the image, Y (subtracted; pass the "
                   "window origin for a whole-screen capture)")
@click.option("--score", type=float, default=0.9, show_default=True,
              help="confidence for detections that carry none")
@click.option("--pretty", is_flag=True)
def vision(detections: str, origin_x: int, origin_y: int, score: float,
           pretty: bool) -> None:
    """Convert screen-parsing detections into openeyes elements (no model)."""
    from openeyes.backends.vision import elements_from_detections
    with open(detections, encoding="utf-8-sig") as detections_file:
        raw = json.loads(detections_file.read())
    elems = elements_from_detections(raw, origin=(origin_x, origin_y), score=score)
    if pretty:
        for e in elems:
            click.echo(
                f"[{e.control_type:>14}] ({e.center.x:>4},{e.center.y:>4}) "
                f"{e.bbox.w}x{e.bbox.h}  '{e.name}'  score={e.score:.2f}"
            )
    else:
        click.echo(json.dumps([e.to_dict() for e in elems], ensure_ascii=False, indent=2))


# ----- resolve --------------------------------------------------------------

@cli.command("resolve")
@click.option("--window", type=int, default=0,
              help="hwnd to resolve (0 = skip the uia tier)")
@click.option("--port", type=int, default=9222, show_default=True,
              help="CDP port (0 = skip the cdp tier)")
@click.option("--url-contains", default=None)
@click.option("--vision-detections", default=None,
              help="detection JSON feeding the vision tier")
@click.option("--max", type=int, default=200)
@click.option("--pretty", is_flag=True)
@json_option
def resolve(window: int, port: int, url_contains: str | None,
            vision_detections: str | None, max: int, pretty: bool,
            as_json: bool) -> None:
    """Walk the backend chain (uia -> cdp -> vision) and report who answered."""
    from openeyes.core.resolve import resolve_elements
    vision_elements = None
    if vision_detections:
        from openeyes.backends.vision import elements_from_detections
        with open(vision_detections, encoding="utf-8-sig") as detections_file:
            raw = json.loads(detections_file.read())
        vision_elements = elements_from_detections(raw)
    result = resolve_elements(
        hwnd=window or None,
        port=port or None,
        url_contains=url_contains,
        vision_elements=vision_elements,
    )
    elements = result.elements[:max]
    payload = result.to_dict()
    payload["elements"] = payload["elements"][:max]
    if as_json or wants_json():
        emit_json(payload)
        return
    if pretty:
        click.echo(f"used_backend: {result.used_backend or '(none)'}")
        for a in result.attempts:
            mark = "ok " if a.ok else "skip"
            click.echo(f"  [{mark}] {a.backend:<7} count={a.count} {a.reason}")
        for e in elements:
            click.echo(
                f"[{e.control_type:>14}] ({e.center.x:>4},{e.center.y:>4}) "
                f"{e.bbox.w}x{e.bbox.h}  '{e.name}'  backend={e.backend}"
            )
    else:
        emit_json(payload)


# ----- native ---------------------------------------------------------------

@cli.group()
def native() -> None:
    """Find an application's own way to be driven (CLI / URL / shell)."""


@native.command("find")
@click.argument("app")
@click.option("--cli-name", "cli_names", multiple=True,
              help="a CLI name to look for (repeatable)")
@click.option("--scheme", "schemes", multiple=True,
              help="a URL scheme to look for (repeatable)")
@click.option("--exe", "exe_names", multiple=True,
              help="an App Paths entry to look for (repeatable)")
@json_option
def native_find(app: str, cli_names: tuple[str, ...], schemes: tuple[str, ...],
                exe_names: tuple[str, ...], as_json: bool) -> None:
    """Report the native surfaces an application offers.

    A native surface is cheaper and more deterministic than driving the
    window: a command line, a URL scheme, a registered executable or a
    Store AUMID. When none is found the report says so, so "nothing
    found" is never confused with "nothing looked for".
    """
    from openeyes.core.native import discover
    try:
        report = discover(app, cli_names=list(cli_names) or None,
                          schemes=list(schemes) or None,
                          exe_names=list(exe_names) or None)
    except Exception as exc:
        emit_error(f"could not look for native surfaces of {app!r}: {exc}",
                   code=4, app=app)
        return
    emit_json(report.to_dict())
    if not report.found:
        sys.exit(2)


# ----- webview -------------------------------------------------------------

@cli.group()
def webview() -> None:
    """Reach the DOM inside a WebView2 desktop app (Tauri / Wails / Electron)."""


@webview.command("describe")
@click.option("--port", type=int, default=9333, show_default=True)
@json_option
def webview_describe(port: int, as_json: bool) -> None:
    """Report whether a web view exposes a DevTools endpoint."""
    from openeyes.backends import webview2
    report = webview2.describe(port)
    emit_json(report)
    if not report["reachable"]:
        sys.exit(2)


@webview.command("launch")
@click.option("--exe", required=True, help="the desktop shell to start")
@click.option("--port", type=int, default=9333, show_default=True)
@click.option("--wait", type=float, default=20.0, show_default=True)
@json_option
def webview_launch(exe: str, port: int, wait: float, as_json: bool) -> None:
    """Start a shell with a DevTools port for its web view.

    The shell must be closed first: the environment variable that opens
    the port is only read when the web view is created.
    """
    from openeyes.backends import webview2
    report = webview2.launch_shell(exe, port=port, wait_s=wait)
    emit_json(report)
    if not report["launched"]:
        sys.exit(3)


# ----- app lifecycle -------------------------------------------------------

@cli.group()
def app() -> None:
    """Inspect and revive an app (window gone / process gone)."""


@app.command("state")
@click.option("--title-contains")
@click.option("--class-name")
@click.option("--process-name")
@json_option
def app_state_cmd(title_contains: str | None, class_name: str | None,
                 process_name: str | None, as_json: bool) -> None:
    """Report whether the app is running, window-gone, or not running."""
    from openeyes.core.lifecycle import app_state
    try:
        state = app_state(title_contains=title_contains, class_name=class_name,
                          process_name=process_name)
    except Exception as exc:
        emit_error(f"could not read the app state: {exc}", code=4)
        return
    emit_json(state.to_dict())


@app.command("ensure")
@click.option("--title-contains")
@click.option("--class-name")
@click.option("--process-name")
@click.option("--exe", default=None, help="executable to start")
@click.option("--aumid", default=None,
              help="Store app id, e.g. Family!App")
@click.option("--timeout", type=float, default=30.0, show_default=True)
@click.option("--dry-run/--go", default=True,
              help="default only reports what would be done")
@json_option
def app_ensure_cmd(title_contains: str | None, class_name: str | None,
                  process_name: str | None, exe: str | None, aumid: str | None,
                  timeout: float, dry_run: bool, as_json: bool) -> None:
    """Make sure the app is alive and usable, then prove it."""
    from openeyes.core.lifecycle import ensure_app
    try:
        result = ensure_app(title_contains=title_contains,
                            class_name=class_name,
                            process_name=process_name, exe=exe, aumid=aumid,
                            timeout=timeout, dry_run=dry_run)
    except Exception as exc:
        emit_error(f"could not ensure the app: {exc}", code=4)
        return
    emit_json(result.to_dict())
    if not result.ok and not dry_run:
        sys.exit(5)


def main() -> int:
    """Console entrypoint."""
    try:
        cli()
    except click.UsageError as e:
        click.echo(str(e), err=True)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


