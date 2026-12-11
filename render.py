"""Draws diagrams: Mermaid flowcharts (via Mermaid CLI) and data charts (via matplotlib)."""
import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # draw to files only, no windows
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

log = logging.getLogger("agent")

NAVY = "#1f3864"
PALETTE = ["#2e75b6", "#ed7d31", "#70ad47", "#7030a0", "#c00000", "#ffc000"]


# ---------------------------------------------------------------- Mermaid

def _quote_labels(source: str) -> str:
    """Gemini often writes labels like A[Load balancer (ALB)], which Mermaid rejects.
    Wrapping such labels in quotes fixes it."""
    source = re.sub(r'\[([^\]"\n]*[()][^\]"\n]*)\]', r'["\1"]', source)
    source = re.sub(r'\{([^}"\n]*[()][^}"\n]*)\}', r'{"\1"}', source)
    return source


def render_mermaid(source: str, out_png: Path) -> bool:
    mmdc = shutil.which("mmdc")
    if not mmdc:
        log.warning("    Mermaid CLI (mmdc) not found - flowcharts will be left as text.")
        return False

    src = out_png.with_suffix(".mmd")
    src.write_text(_quote_labels(source.strip()), encoding="utf-8")

    cmd = [mmdc, "-i", str(src), "-o", str(out_png), "-b", "white", "-s", "2"]
    puppeteer_cfg = os.getenv("MERMAID_PUPPETEER_CONFIG", "").strip()
    if puppeteer_cfg:
        cmd += ["-p", puppeteer_cfg]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=180)
    except (subprocess.TimeoutExpired, OSError) as e:
        log.warning("    Mermaid failed: %s", e)
        return False
    if r.returncode != 0 or not out_png.exists():
        log.warning("    Mermaid could not draw a diagram: %s", (r.stderr or r.stdout)[-300:].strip())
        return False
    return True


# ----------------------------------------------------------------- Charts

def _new_axes(spec: dict):
    fig, ax = plt.subplots(figsize=(7, 4.2), dpi=200)
    ax.set_title(spec.get("title", ""), fontsize=11, fontweight="bold", color=NAVY)
    ax.set_xlabel(spec.get("x_label", ""))
    ax.set_ylabel(spec.get("y_label", ""))
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    return fig, ax


def _bar(ax, spec):
    labels = spec.get("labels", [])
    series = spec.get("series", [])
    x = np.arange(len(labels))
    n = max(1, len(series))
    width = 0.8 / n
    for i, s in enumerate(series):
        ax.bar(x + (i - (n - 1) / 2) * width, s.get("values", []), width,
               label=s.get("name"), color=PALETTE[i % len(PALETTE)])
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    if any(s.get("name") for s in series) and n > 1:
        ax.legend(frameon=False)


def _line(ax, spec):
    labels = spec.get("labels", [])
    x = np.arange(len(labels))
    for i, s in enumerate(spec.get("series", [])):
        ax.plot(x, s.get("values", []), marker="o", label=s.get("name"),
                color=PALETTE[i % len(PALETTE)], linewidth=2)
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    if len(spec.get("series", [])) > 1:
        ax.legend(frameon=False)


def _scatter(ax, spec):
    pts = np.array(spec.get("points", []), dtype=float)
    ax.scatter(pts[:, 0], pts[:, 1], s=55, color=PALETTE[0], zorder=3, label="Data points")
    if spec.get("fit_line") and len(pts) >= 2:
        m, b = np.polyfit(pts[:, 0], pts[:, 1], 1)
        xs = np.linspace(pts[:, 0].min() - 0.5, pts[:, 0].max() + 0.5, 100)
        ax.plot(xs, m * xs + b, color="black", linewidth=2, label="Line of best fit")
        if spec.get("show_residuals"):
            ax.vlines(pts[:, 0], pts[:, 1], m * pts[:, 0] + b, colors="#c00000",
                      linewidth=2, label="Residual (error)")
    ax.legend(frameon=False)


def _clusters(ax, spec):
    for i, g in enumerate(spec.get("groups", [])):
        pts = np.array(g.get("points", []), dtype=float)
        if len(pts):
            ax.scatter(pts[:, 0], pts[:, 1], s=50, color=PALETTE[i % len(PALETTE)],
                       label=g.get("name"), zorder=3)
    cents = np.array(spec.get("centroids", []), dtype=float)
    if len(cents):
        ax.scatter(cents[:, 0], cents[:, 1], marker="X", s=170, color="black",
                   edgecolor="white", linewidth=1.2, label="Centroid", zorder=4)
    ax.legend(frameon=False)


def _sigmoid(ax, spec):
    z = np.linspace(-8, 8, 400)
    ax.plot(z, 1 / (1 + np.exp(-z)), color=PALETTE[0], linewidth=2.5)
    th = spec.get("threshold")
    if th is not None:
        ax.axhline(th, color="grey", linestyle="--", linewidth=1)
        ax.text(-7.8, th + 0.03, f"threshold = {th}", color="grey", fontsize=8)
    ax.set_ylim(-0.03, 1.03)
    if not spec.get("x_label"):
        ax.set_xlabel("z")
    if not spec.get("y_label"):
        ax.set_ylabel("P(y = 1)")


def _normal_curve(ax, spec):
    mean = float(spec.get("mean", 0))
    sd = float(spec.get("sd", 1)) or 1.0
    x = np.linspace(mean - 4 * sd, mean + 4 * sd, 400)
    y = np.exp(-0.5 * ((x - mean) / sd) ** 2) / (sd * np.sqrt(2 * np.pi))
    ax.plot(x, y, color=PALETTE[0], linewidth=2.5)
    lo, hi = spec.get("shade_from"), spec.get("shade_to")
    if lo is not None and hi is not None:
        mask = (x >= float(lo)) & (x <= float(hi))
        ax.fill_between(x[mask], y[mask], color=PALETTE[0], alpha=0.25)
    ax.set_yticks([])


_DRAWERS = {
    "bar": _bar, "line": _line, "scatter": _scatter, "clusters": _clusters,
    "sigmoid": _sigmoid, "normal_curve": _normal_curve,
}


def render_chart(spec_text: str, out_png: Path) -> bool:
    text = spec_text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        spec = json.loads(text)
        drawer = _DRAWERS[str(spec.get("type", "")).lower()]
    except (ValueError, KeyError, AttributeError):
        log.warning("    A chart spec from Gemini could not be read; leaving it as text.")
        return False
    try:
        fig, ax = _new_axes(spec)
        drawer(ax, spec)
        fig.tight_layout()
        fig.savefig(out_png)
        plt.close(fig)
        return True
    except Exception as e:  # bad numbers etc.
        plt.close("all")
        log.warning("    Could not draw a chart: %s", e)
        return False
