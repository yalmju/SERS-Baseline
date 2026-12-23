"""
SERS Baseline Correction (PyQt6 + pybaselines).

Input  :
  - .txt : col 0 = (index or) wavenumber, cols 1..N = spectra (whitespace separated).
           If the first column is monotonically increasing 1,2,3... it is treated
           as a row index and the second column becomes the wavenumber.
  - .csv : Raman mapping file with two metadata lines ("X num,<nx>" / "Y num,<ny>"),
           a header row "X,Y,<wn1>,<wn2>,...", and one data row per pixel
           "<x>,<y>,<intensity1>,<intensity2>,...".

Output : <name>_corrected.csv
  - TXT input  → wavenumber, spec_..., mean, sd.
  - CSV mapping input → preserves the source X num / Y num / X,Y,wn layout
    with one corrected spectrum per pixel row.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd
from PyQt6.QtCore import QSize, Qt, QTimer
from PyQt6.QtGui import QFont, QFontDatabase, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFileDialog, QLabel, QPushButton,
    QComboBox, QDoubleSpinBox, QSpinBox, QVBoxLayout, QFormLayout,
    QHBoxLayout, QMessageBox, QCheckBox, QStatusBar, QListWidget,
    QScrollArea, QToolButton, QSizePolicy,
)
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.backends.backend_qtagg import NavigationToolbar2QT as NavToolbar
from matplotlib.collections import LineCollection
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.figure import Figure
from pybaselines import Baseline


@dataclass
class MappingMeta:
    """Spatial layout of a Raman 2-D mapping CSV — needed to save corrected
    output back in the same X num/Y num/X,Y,wn pixel-row format the instrument
    produced."""
    nx: int                 # value of the "X num,<n>" header
    ny: int                 # value of the "Y num,<n>" header
    xy: np.ndarray          # (n_pixels, 2) X, Y coordinates per pixel, in load order
    trailing_comma: bool    # whether the source file appended an empty trailing column


def _clean_table(df: pd.DataFrame) -> pd.DataFrame:
    """Numbers only: skip a title row and empty columns, refuse gaps in the data."""
    num = df.apply(pd.to_numeric, errors="coerce")
    if len(num) > 1 and num.iloc[0].isna().all():
        num = num.iloc[1:]
    num = num.dropna(axis=1, how="all").dropna(axis=0, how="all")
    if num.shape[1] < 2:
        raise ValueError(f"expected >=2 number columns, found {num.shape[1]}")
    bad = np.argwhere(~np.isfinite(num.to_numpy(dtype=float)))
    if len(bad):
        row, col = num.index[bad[0][0]] + 1, num.columns[bad[0][1]] + 1
        raise ValueError(
            f"{len(bad)} blank or non-number cell(s), first at row {row}, column {col}"
        )
    return num.reset_index(drop=True).set_axis(range(num.shape[1]), axis=1).astype(float)


def load_sers_txt(path: Path) -> tuple[pd.DataFrame, MappingMeta | None]:
    df = pd.read_csv(path, sep=r"\s+", header=None, engine="python")
    df = _clean_table(df)

    first = df.iloc[:, 0].to_numpy()
    if (
        df.shape[1] >= 3
        and np.allclose(first, np.arange(1, len(first) + 1))
    ):
        df = df.iloc[:, 1:].reset_index(drop=True)

    n = df.shape[1] - 1
    df.columns = ["wavenumber"] + [f"spec_{i:02d}" for i in range(1, n + 1)]
    return df, None


def load_sers_csv_mapping(path: Path) -> tuple[pd.DataFrame, MappingMeta | None]:
    """Load Raman mapping CSV: 2 metadata lines + 'X,Y,wn...' header + pixel rows.

    Falls back to the plain whitespace/csv layout used by load_sers_txt when the
    file does not start with the 'X num' / 'Y num' header (so a CSV that simply
    mirrors the TXT layout still works).
    """
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        first = fh.readline()
        second = fh.readline()
        header_line = fh.readline()

    if not first.lower().lstrip().startswith("x num"):
        try:
            df = pd.read_csv(path, header=None)
        except Exception:
            df = pd.read_csv(path, sep=r"\s+", header=None, engine="python")
        df = _clean_table(df)
        n = df.shape[1] - 1
        df.columns = ["wavenumber"] + [f"spec_{i:02d}" for i in range(1, n + 1)]
        return df, None

    def _meta_int(line: str, key: str) -> int:
        toks = [t.strip() for t in line.split(",")]
        if len(toks) < 2:
            raise ValueError(f"could not parse '{key}' metadata from line: {line!r}")
        try:
            return int(float(toks[1]))
        except ValueError as e:
            raise ValueError(f"could not parse '{key}' value: {e}") from e
    nx = _meta_int(first, "X num")
    ny = _meta_int(second, "Y num")

    raw_tokens = header_line.rstrip("\r\n").split(",")
    trailing_comma = len(raw_tokens) > 0 and raw_tokens[-1].strip() == ""
    header_tokens = [t.strip() for t in raw_tokens]
    while header_tokens and header_tokens[-1] == "":
        header_tokens.pop()
    if (
        len(header_tokens) < 3
        or header_tokens[0].upper() != "X"
        or header_tokens[1].upper() != "Y"
    ):
        raise ValueError("mapping CSV header must start with 'X,Y,<wavenumbers...>'")
    try:
        wn = np.asarray(header_tokens[2:], dtype=float)
    except ValueError as e:
        raise ValueError(f"could not parse wavenumbers from header: {e}") from e

    data = pd.read_csv(path, skiprows=3, header=None).dropna(axis=1, how="all").to_numpy()
    expected_cols = len(header_tokens)
    if data.shape[1] != expected_cols:
        raise ValueError(
            f"data row width {data.shape[1]} does not match header width {expected_cols}"
        )

    data = data.astype(float)
    bad = np.argwhere(~np.isfinite(data))
    if len(bad):
        raise ValueError(
            f"{len(bad)} blank cell(s), first at row {bad[0][0] + 4}, column {bad[0][1] + 1}"
        )
    xy = data[:, :2]
    spectra = data[:, 2:].T

    col_names = ["wavenumber"] + [
        f"spec_x{xy[i, 0]:g}_y{xy[i, 1]:g}" for i in range(spectra.shape[1])
    ]
    block = np.column_stack([wn, spectra])
    df = pd.DataFrame(block, columns=col_names)

    meta = MappingMeta(nx=nx, ny=ny, xy=xy.astype(float), trailing_comma=trailing_comma)
    return df, meta


def load_sers_file(path: Path) -> tuple[pd.DataFrame, MappingMeta | None]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return load_sers_csv_mapping(path)
    return load_sers_txt(path)


def save_corrected_mapping(
    path: str | Path,
    wavenumber: np.ndarray,
    corrected: np.ndarray,
    meta: MappingMeta,
) -> None:
    """Write the baseline-corrected mapping back in the source X num / Y num /
    X,Y,wn... layout. corrected is shape (n_wavenumbers, n_pixels), same order
    as meta.xy."""
    n_pix = meta.xy.shape[0]
    if corrected.shape[1] != n_pix:
        raise ValueError(
            f"corrected has {corrected.shape[1]} spectra but meta has {n_pix} pixels"
        )
    if corrected.shape[0] != wavenumber.shape[0]:
        raise ValueError("wavenumber length does not match corrected row count")

    def _fmt(v: float) -> str:
        # match the source CSV: integer-valued coords print without a decimal
        if float(v).is_integer():
            return str(int(v))
        return f"{v:g}"

    tail = "," if meta.trailing_comma else ""
    wn_str = ",".join(f"{w:.10g}" for w in wavenumber)

    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(f"X num,{meta.nx}\n")
        fh.write(f"Y num,{meta.ny}\n")
        fh.write(f"X,Y,{wn_str}{tail}\n")
        for i in range(n_pix):
            x_s = _fmt(meta.xy[i, 0])
            y_s = _fmt(meta.xy[i, 1])
            vals = ",".join(f"{v:.6f}" for v in corrected[:, i])
            fh.write(f"{x_s},{y_s},{vals}{tail}\n")


def despike_spectra(
    spectra: np.ndarray, threshold: float = 7.0, window: int = 5
) -> np.ndarray:
    """Remove narrow spikes (cosmic rays / detector glitches) from each spectrum.

    Uses a Hampel filter: compare every point to a rolling median; a point that
    deviates by more than `threshold` robust standard deviations (scaled MAD) is
    treated as a spike and replaced by the local median. Real Raman bands span
    several points and stay close to their neighbourhood median, so they survive;
    1-2 point spikes do not. `window` is the rolling-median width in points
    (forced odd). Operates column-by-column; returns a new array.
    """
    spectra = np.asarray(spectra, dtype=float)
    n = spectra.shape[0]
    if n < 3:
        return spectra.copy()
    k = max(3, int(window))
    if k % 2 == 0:
        k += 1
    if k > n:
        k = n if n % 2 == 1 else n - 1

    from scipy.signal import medfilt

    out = spectra.copy()
    for j in range(out.shape[1]):
        y = out[:, j]
        med = medfilt(y, kernel_size=k)
        dev = np.abs(y - med)
        # robust sigma estimate; 1.4826 makes MAD a consistent std estimator
        sigma = 1.4826 * np.median(dev)
        if sigma <= 0:
            # Very clean data: most residuals are exactly 0, so the MAD collapses.
            # Fall back to a scale from the non-zero residuals so only gross
            # spikes (≫ local curvature) are caught, not smooth peak tips.
            nz = dev[dev > 0]
            if nz.size == 0:
                continue
            sigma = 1.4826 * np.median(nz)
            if sigma <= 0:
                continue
        spikes = dev > threshold * sigma
        y[spikes] = med[spikes]
    return out


def compute_baselines(
    wn: np.ndarray, spectra: np.ndarray, algo: str, lam: float, p: float, max_iter: int
) -> np.ndarray:
    fitter = Baseline(x_data=wn)
    out = np.empty_like(spectra, dtype=float)
    for i in range(spectra.shape[1]):
        y = spectra[:, i].astype(float)
        if algo == "ALS":
            bkg, _ = fitter.asls(y, lam=lam, p=p, max_iter=max_iter)
        elif algo == "airPLS":
            bkg, _ = fitter.airpls(y, lam=lam, max_iter=max_iter)
        else:
            raise ValueError(f"unknown algorithm: {algo}")
        out[:, i] = bkg
    return out


# Files with more spectra than this are only refitted when Apply is pressed.
LIVE_MAX_SPECTRA = 300


@dataclass(frozen=True)
class FitParams:
    despike: bool
    threshold: float
    window: int
    algo: str
    lam: float
    p: float
    max_iter: int


@dataclass
class Dataset:
    """One loaded file together with its latest fit."""
    path: Path
    df: pd.DataFrame
    meta: MappingMeta | None
    spec_cols: list[str] = field(init=False)
    baselines: np.ndarray | None = None
    corrected: np.ndarray | None = None
    fit_params: FitParams | None = None     # settings the stored fit was made with

    def __post_init__(self) -> None:
        self.spec_cols = [c for c in self.df.columns if c != "wavenumber"]

    def fit(self, prm: FitParams) -> None:
        if self.fit_params == prm:
            return
        wn = self.df["wavenumber"].to_numpy(dtype=float)
        Y = self.df[self.spec_cols].to_numpy(dtype=float)
        if prm.despike:
            Y = despike_spectra(Y, threshold=prm.threshold, window=prm.window)
        B = compute_baselines(wn, Y, prm.algo, prm.lam, prm.p, prm.max_iter)
        self.baselines, self.corrected, self.fit_params = B, Y - B, prm

    def save(self, path: str | Path) -> None:
        wn = self.df["wavenumber"].to_numpy(dtype=float)
        # Mapping input → write back in the same X num/Y num/X,Y,wn pixel-row
        # layout so it stays usable as a 2-D map downstream.
        if self.meta is not None:
            save_corrected_mapping(path, wn, self.corrected, self.meta)
            return
        # Non-mapping (TXT stack): wavenumber + spectra columns + summary stats.
        spectra = pd.DataFrame(self.corrected, columns=self.spec_cols)
        pd.concat(
            [
                pd.Series(wn, name="wavenumber"),
                spectra,
                spectra.mean(axis=1).rename("mean"),
                spectra.std(axis=1, ddof=1).rename("sd"),
            ],
            axis=1,
        ).to_csv(path, index=False)


def unique_names(stems: list[str], suffix: str = "") -> list[str]:
    """stem + suffix for each entry, numbered (_2, _3 ...) when they repeat."""
    used: set[str] = set()
    names = []
    for stem in stems:
        name, k = f"{stem}{suffix}", 2
        while name.lower() in used:
            name, k = f"{stem}{suffix}_{k}", k + 1
        used.add(name.lower())
        names.append(name)
    return names


def output_names(paths: list[Path]) -> list[str]:
    return [f"{n}.csv" for n in unique_names([p.stem for p in paths], "_corrected")]


def stack_table(files: list[Dataset], gap_percent: float) -> tuple[pd.DataFrame, list[tuple]]:
    """Mean corrected spectrum of every file, plus a copy shifted up for stacking.

    The step between files is gap_percent of the tallest mean spectrum. Returns
    the table to save and (name, wavenumber, shifted) curves to draw. Files that
    share one wavenumber axis get a single wavenumber column, otherwise each file
    keeps its own so that nothing is interpolated.
    """
    names = unique_names([d.path.stem for d in files])
    wns = [d.df["wavenumber"].to_numpy(dtype=float) for d in files]
    means = [d.corrected.mean(axis=1) for d in files]
    step = gap_percent / 100 * max(np.nanmax(m) - np.nanmin(m) for m in means)
    shifted = [m + i * step for i, m in enumerate(means)]
    if all(len(w) == len(wns[0]) and np.allclose(w, wns[0]) for w in wns):
        cols = [("wavenumber", wns[0])]
        cols += list(zip(names, means))
        cols += [(f"{n}_offset", y) for n, y in zip(names, shifted)]
    else:
        cols = []
        for n, w, m, y in zip(names, wns, means, shifted):
            cols += [(f"{n}_wavenumber", w), (n, m), (f"{n}_offset", y)]
    table = pd.concat([pd.Series(v, name=k) for k, v in cols], axis=1)
    return table, list(zip(names, wns, shifted))


def map_grid(meta: MappingMeta) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """X centres, Y centres, and the pixel number in each (y, x) cell; -1 = not measured."""
    n = len(meta.xy)
    xs, col = np.unique(np.round(meta.xy[:, 0], 3), return_inverse=True)
    ys, row = np.unique(np.round(meta.xy[:, 1], 3), return_inverse=True)
    if len(xs) * len(ys) > max(4 * n, meta.nx * meta.ny):
        # Stage positions that jitter from pixel to pixel: trust X num and Y num instead.
        if n != meta.nx * meta.ny:
            raise ValueError("the X, Y positions do not form a grid")
        order = np.lexsort((meta.xy[:, 0], meta.xy[:, 1])).reshape(meta.ny, meta.nx)
        for k in range(meta.ny):
            order[k] = order[k][np.argsort(meta.xy[order[k], 0])]
        return meta.xy[order, 0].mean(axis=0), meta.xy[order, 1].mean(axis=1), order
    index = np.full((len(ys), len(xs)), -1)
    index[row, col] = np.arange(n)
    return xs, ys, index


def peak_window(wn: np.ndarray, peak: float, half: float) -> np.ndarray:
    """Points within peak ± half, or the nearest point when none falls inside."""
    inside = np.abs(wn - peak) <= half + 1e-9
    if not inside.any():
        inside[np.argmin(np.abs(wn - peak))] = True
    return inside


def map_values(wn: np.ndarray, Y: np.ndarray, peak: float, half: float, area: bool) -> np.ndarray:
    """One number per pixel: the highest point, or the area, of Y within peak ± half."""
    inside = peak_window(wn, peak, half)
    if not area:
        return Y[inside].max(axis=0)
    order = np.argsort(wn[inside])
    x, y = wn[inside][order], Y[inside][order]
    return ((y[1:] + y[:-1]) / 2 * np.diff(x)[:, None]).sum(axis=0)


# ---------------- look ----------------
GRAY, BROWN, SAND = "#8A8784", "#984602", "#D9A066"
INK = "#1F2430"
SERIES = [GRAY, BROWN, SAND, "#4A3323"]     # gray to brown, apart in lightness

PLOT_STYLE = {
    # listed by name so Korean file names fall back to Malgun Gothic glyph by glyph
    "font.family": ["Arial", "Malgun Gothic", "DejaVu Sans"],
    "font.size": 12,
    "axes.labelsize": 14,
    "axes.unicode_minus": False,
    "axes.linewidth": 1.0,
    "axes.labelpad": 6,
    "axes.xmargin": 0.01,
    "mathtext.fontset": "custom",
    "mathtext.rm": "Arial",
    "mathtext.it": "Arial:italic",
    "mathtext.bf": "Arial:bold",
    "xtick.direction": "out",
    "ytick.direction": "out",
    "xtick.major.size": 6,
    "ytick.major.size": 6,
    "xtick.minor.size": 3,
    "ytick.minor.size": 3,
    "xtick.major.width": 1.0,
    "ytick.major.width": 1.0,
    "xtick.minor.width": 1.0,
    "ytick.minor.width": 1.0,
    "xtick.minor.visible": True,
    "ytick.minor.visible": True,
    "xtick.minor.ndivs": 2,
    "ytick.minor.ndivs": 2,
    "legend.frameon": False,
    "legend.fontsize": 11,
    "savefig.dpi": 300,     # images saved from the toolbar
}

ASSETS = Path(__file__).resolve().parent / "assets"

# {assets} is filled in by apply_theme
APP_QSS = """
* { font-family: "Outfit", "Segoe UI", "Malgun Gothic"; font-size: 10pt; }
QMainWindow, #sidebar, #settings, #foldBody { background: #FFFFFF; }
#sidebar { border-right: 1px solid #E6E8EC; }
QScrollArea { background: #FFFFFF; border: none; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: #D3D7DE; border-radius: 4px; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }

#plotPanel, #plotPanel QToolBar { background: #FFFFFF; border: none; }
#plotPanel QToolButton { border: none; border-radius: 6px; padding: 5px; }
#plotPanel QToolButton:hover { background: #F1F3F6; }
#plotPanel QToolButton:checked { background: #F5E9DE; }
QStatusBar { background: #FFFFFF; color: #73767D; border-top: 1px solid #E6E8EC; }

QLabel, QCheckBox { color: #3D4046; }
QLabel:disabled, QCheckBox:disabled { color: #A3A9B4; }
#section { color: #1B1C1F; font-weight: 600; }
#fileInfo { color: #73767D; }

QPushButton {
    background: #FFFFFF; color: #1B1C1F; border: 1px solid #D5D9E0;
    border-radius: 8px; padding: 0 12px; min-height: 32px;
}
QPushButton:hover { background: #F6F7F9; }
QPushButton:pressed { background: #ECEEF2; }
QPushButton:focus { border-color: #984602; }
QPushButton:disabled { color: #A3A9B4; border-color: #E6E8EC; }
#primary { background: #984602; color: #FFFFFF; border-color: #984602; font-weight: 600; }
#primary:hover { background: #833C02; }
#primary:pressed { background: #6B3101; }
#primary:focus { border-color: #6B3101; }
#primary:disabled { background: #DDC3AC; color: #FFFFFF; border-color: #DDC3AC; }
#small { padding: 0 10px; min-height: 22px; border-radius: 7px; }

QSpinBox, QDoubleSpinBox, QComboBox {
    background: #F3F4F6; color: #1B1C1F; border: 1px solid #F3F4F6;
    border-radius: 7px; padding: 0 8px; min-height: 26px;
    selection-background-color: #984602; selection-color: #FFFFFF;
}
QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover { border-color: #D5D9E0; }
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { background: #FFFFFF; border-color: #984602; }
QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled { color: #A3A9B4; }
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {
    subcontrol-origin: border; width: 24px; border: none; background: transparent;
}
QAbstractSpinBox::up-button { subcontrol-position: top right; }
QAbstractSpinBox::down-button { subcontrol-position: bottom right; }
QAbstractSpinBox::up-arrow { image: url("{assets}/up.png"); width: 9px; height: 9px; }
QAbstractSpinBox::down-arrow { image: url("{assets}/down.png"); width: 9px; height: 9px; }
QAbstractSpinBox { min-height: 24px; padding: 0 4px; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox::down-arrow { image: url("{assets}/down.png"); width: 10px; height: 10px; }
QComboBox QAbstractItemView {
    background: #FFFFFF; color: #1B1C1F; border: 1px solid #D5D9E0; outline: 0;
    selection-background-color: #F5E9DE; selection-color: #1B1C1F;
}

QCheckBox { spacing: 8px; min-height: 24px; }
QCheckBox::indicator {
    width: 16px; height: 16px; border: 1px solid #B9BFCA; border-radius: 5px; background: #FFFFFF;
}
QCheckBox::indicator:hover, QCheckBox::indicator:focus { border-color: #984602; }
QCheckBox::indicator:checked {
    background: #984602; border-color: #984602; image: url("{assets}/check.png");
}
QCheckBox::indicator:disabled { background: #F3F4F6; border-color: #E0E3E8; }
QCheckBox::indicator:checked:disabled { background: #DDC3AC; border-color: #DDC3AC; }

#fileList { background: #F7F8FA; border: none; border-radius: 8px; padding: 4px; outline: 0; }
#fileList::item { height: 26px; padding: 0 8px; border-radius: 6px; color: #3D4046; }
#fileList::item:hover { background: #ECEEF2; }
#fileList::item:selected { background: #F5E9DE; color: #6B3101; }

#foldSection { border-top: 1px solid #E6E8EC; }
#fold {
    border: none; padding: 0; min-height: 36px; text-align: left;
    color: #1B1C1F; font-weight: 600;
}
#fold:hover, #fold:focus { color: #984602; }
"""


def apply_theme(app: QApplication) -> None:
    """Light window theme plus Origin-like plot styling. Call before MainWindow()."""
    matplotlib.rcParams.update(PLOT_STYLE)
    # The colours above assume a light window, so do not follow Windows dark mode.
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    font = QFont()
    # Outfit ships with the app; it has no Korean, so file names use Malgun Gothic
    QFontDatabase.addApplicationFont(str(ASSETS / "Outfit.ttf"))
    font.setFamilies(["Outfit", "Segoe UI", "Malgun Gothic"])
    font.setPointSize(10)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)
    app.setStyleSheet(APP_QSS.replace("{assets}", ASSETS.as_posix()))
    app.setWindowIcon(QIcon(str(Path(__file__).resolve().parent / "icon.ico")))


def series_colors(n: int) -> list:
    """Distinct grays and browns for a few spectra, a gray-to-brown ramp for many."""
    if n <= len(SERIES):
        return SERIES[:n]
    ramp = LinearSegmentedColormap.from_list("ramp", ["#C9C5C1", "#A98D76", BROWN, "#4F2501"])
    return [ramp(t) for t in np.linspace(0, 1, n)]


def _cell_edges(centres: np.ndarray, other: np.ndarray) -> np.ndarray:
    if len(centres) == 1:       # a single row or column is as wide as the other step
        step = np.diff(other).min() if len(other) > 1 else 1.0
        return centres[0] + np.array([-0.5, 0.5]) * step
    mid = (centres[1:] + centres[:-1]) / 2
    return np.r_[2 * centres[0] - mid[0], mid, 2 * centres[-1] - mid[-1]]


def draw_map(ax, meta: MappingMeta, values: np.ndarray, label: str) -> tuple:
    """Heat map of one value per pixel. Returns the cell edges and pixel numbers."""
    xs, ys, index = map_grid(meta)
    xe, ye = _cell_edges(xs, ys), _cell_edges(ys, xs)
    grid = np.ma.masked_where(index < 0, values[index])
    cmap = LinearSegmentedColormap.from_list("map", ["#FBF5EF", "#E3BE98", "#C47A3A", BROWN, "#3A1B01"])
    mesh = ax.pcolormesh(xe, ye, grid, cmap=cmap)
    ax.set_xlim(xe[0], xe[-1])
    ax.set_ylim(ye[0], ye[-1])
    ratio = (xe[-1] - xe[0]) / (ye[-1] - ye[0])
    ax.set_aspect("equal" if 0.2 <= ratio <= 5 else "auto")     # a line scan fills the box
    ax.set_xlabel("X")
    ax.set_ylabel("Y")
    bar = ax.figure.colorbar(mesh, cax=ax.inset_axes([1.03, 0, 0.045, 1]))
    bar.set_label(label)
    return xe, ye, index


class FoldSection(QWidget):
    """A title that shows or hides the settings below it. Starts folded."""

    def __init__(self, title: str, form: QFormLayout) -> None:
        super().__init__()
        self.setObjectName("foldSection")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.header = QToolButton()
        self.header.setObjectName("fold")
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setIcon(QIcon(str(ASSETS / "right.png")))
        self.header.setIconSize(QSize(12, 12))
        self.header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.header.toggled.connect(self._toggle)
        self.body = QWidget()
        self.body.setObjectName("foldBody")
        form.setContentsMargins(0, 0, 0, 14)
        self.body.setLayout(form)
        self.body.hide()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(self.header)
        box.addWidget(self.body)

    def _toggle(self, on: bool) -> None:
        self.header.setIcon(QIcon(str(ASSETS / ("down.png" if on else "right.png"))))
        self.body.setVisible(on)


def short_name(name: str, limit: int = 28) -> str:
    return name if len(name) <= limit else name[: limit - 9] + "…" + name[-8:]


def draw_lines(ax, x: np.ndarray, Y: np.ndarray, colors, **style) -> str:
    """Draw every column of Y. Returns a note when only part of them is drawn.

    Thousands of lines take seconds per redraw, so above LIVE_MAX_SPECTRA an evenly
    spaced selection is drawn over a band that spans the min and max of all of them.
    """
    n, note = Y.shape[1], ""
    if n > LIVE_MAX_SPECTRA:
        ax.fill_between(x, Y.min(axis=1), Y.max(axis=1), color=GRAY, alpha=0.2, lw=0)
        pick = np.linspace(0, n - 1, LIVE_MAX_SPECTRA).astype(int)
        Y = Y[:, pick]
        colors = [colors[k] for k in pick] if isinstance(colors, list) else colors
        note = f"{len(pick)} of {n} spectra drawn, shade = min to max of all"
    points = np.stack([np.broadcast_to(x[:, None], Y.shape), Y], axis=-1).transpose(1, 0, 2)
    ax.add_collection(LineCollection(points, colors=colors, **style))
    ax.autoscale_view()
    return note


def save_error_text(e: Exception, path: str | Path) -> str:
    if isinstance(e, PermissionError):
        return f"{Path(path).name} cannot be written. Close it if it is open in Excel, then save again."
    return str(e)


def _section(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("section")
    return lbl


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("SERS Baseline Correction")
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1280, screen.width()), min(840, screen.height() - 40))

        self.files: list[Dataset] = []
        self.ds: Dataset | None = None              # the file being shown

        self.btn_open = QPushButton("Open TXT / CSV…")
        self.btn_open.clicked.connect(self.open_files)
        self.lbl_file = QLabel("(no file loaded)")
        self.lbl_file.setObjectName("fileInfo")
        self.lbl_file.setWordWrap(True)

        self.lst_files = QListWidget()
        self.lst_files.setObjectName("fileList")
        self.lst_files.setFixedHeight(114)
        self.lst_files.currentRowChanged.connect(self._select_file)
        self.btn_remove = QPushButton("Remove")
        self.btn_remove.setObjectName("small")
        self.btn_remove.setToolTip("Take the selected file off the list. The file itself is not deleted.")
        self.btn_remove.clicked.connect(self.remove_file)
        self.btn_remove.setEnabled(False)

        self.chk_despike = QCheckBox("Remove cosmic rays (spikes)")
        self.chk_despike.setChecked(True)
        self.chk_despike.setToolTip(
            "Remove narrow cosmic-ray / detector spikes before baseline fitting."
        )
        self.chk_despike.toggled.connect(self._despike_toggled)

        self.spn_spike = QDoubleSpinBox()
        self.spn_spike.setRange(2.0, 30.0)
        self.spn_spike.setDecimals(1)
        self.spn_spike.setValue(7.0)
        self.spn_spike.setSingleStep(0.5)
        self.spn_spike.setToolTip(
            "Sensitivity: lower removes more (also riskier for sharp real peaks)."
        )
        self.spn_spike.valueChanged.connect(self._schedule_preview)

        self.spn_spwin = QSpinBox()
        self.spn_spwin.setRange(3, 21)
        self.spn_spwin.setSingleStep(2)
        self.spn_spwin.setValue(5)
        self.spn_spwin.setToolTip("Rolling-median width in points (odd).")
        self.spn_spwin.valueChanged.connect(self._schedule_preview)

        # debounce live despike preview so dragging a spinbox doesn't recompute
        # on every intermediate value
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self._refresh_preview)

        self.cmb_algo = QComboBox()
        self.cmb_algo.addItems(["ALS", "airPLS"])
        self.cmb_algo.currentTextChanged.connect(self._algo_changed)

        self.spn_lam = QDoubleSpinBox()
        self.spn_lam.setRange(1e2, 1e10)
        self.spn_lam.setDecimals(0)
        self.spn_lam.setValue(1e5)
        self.spn_lam.setSingleStep(1e4)

        self.spn_p = QDoubleSpinBox()
        self.spn_p.setRange(1e-4, 0.5)
        self.spn_p.setDecimals(4)
        self.spn_p.setValue(0.01)
        self.spn_p.setSingleStep(0.005)

        self.spn_iter = QSpinBox()
        self.spn_iter.setRange(5, 500)
        self.spn_iter.setValue(50)

        for spin in (self.spn_lam, self.spn_p, self.spn_iter):
            spin.valueChanged.connect(self._schedule_preview)

        self.chk_live = QCheckBox("Update as I change values")
        self.chk_live.setChecked(True)
        self.chk_live.setToolTip(
            f"Refit automatically. Files with more than {LIVE_MAX_SPECTRA} spectra "
            "still need Apply."
        )
        self.chk_live.toggled.connect(self._schedule_preview)

        self.btn_apply = QPushButton("Apply baseline")
        self.btn_apply.setObjectName("primary")
        self.btn_apply.clicked.connect(self.apply_baseline)
        self.btn_apply.setEnabled(False)

        self.cmb_spec = QComboBox()
        self.cmb_spec.addItem("All overlay")
        self.cmb_spec.currentIndexChanged.connect(self._update_plot)

        self.chk_show_baseline = QCheckBox("Show baseline on RAW")
        self.chk_show_baseline.setChecked(False)
        self.chk_show_baseline.toggled.connect(self._update_plot)

        self.chk_show_mean = QCheckBox("Show mean ± sd on corrected")
        self.chk_show_mean.setChecked(False)
        self.chk_show_mean.toggled.connect(self._update_plot)

        self.chk_stack = QCheckBox("Stack all files")
        self.chk_stack.setToolTip("Mean corrected spectrum of every file, one above the other.")
        self.chk_stack.toggled.connect(self._stack_toggled)

        self.spn_gap = QSpinBox()
        self.spn_gap.setRange(0, 300)
        self.spn_gap.setSingleStep(10)
        self.spn_gap.setValue(60)
        self.spn_gap.setSuffix(" %")
        self.spn_gap.setToolTip("Distance between files, relative to the tallest spectrum.")
        self.spn_gap.setEnabled(False)
        self.spn_gap.valueChanged.connect(self._update_plot)

        self.btn_save_stack = QPushButton("Save stack CSV…")
        self.btn_save_stack.clicked.connect(self.save_stack)
        self.btn_save_stack.setEnabled(False)

        self.chk_map = QCheckBox("Show map")
        self.chk_map.setToolTip("Draw one value per pixel. Click a pixel to see its spectrum.")
        self.chk_map.toggled.connect(self._map_toggled)
        self.spn_peak = QDoubleSpinBox()
        self.spn_peak.setRange(0, 10000)
        self.spn_peak.setDecimals(1)
        self.spn_peak.setKeyboardTracking(False)
        self.spn_peak.setToolTip("Raman shift to map, in cm⁻¹.")
        self.spn_half = QDoubleSpinBox()
        self.spn_half.setRange(0, 500)
        self.spn_half.setDecimals(1)
        self.spn_half.setValue(10)
        self.spn_half.setPrefix("± ")
        self.spn_half.setKeyboardTracking(False)
        self.spn_half.setToolTip("Range around the peak that is searched or summed, in cm⁻¹.")
        self.cmb_value = QComboBox()
        self.cmb_value.addItems(["Height", "Area"])
        self.cmb_value.setToolTip("Height: highest corrected point in the range. Area: area under it.")
        self.spn_peak.valueChanged.connect(self._update_plot)
        self.spn_half.valueChanged.connect(self._update_plot)
        self.cmb_value.currentIndexChanged.connect(self._update_plot)
        self.btn_map_png = QPushButton("Map PNG…")
        self.btn_map_png.clicked.connect(self.save_map_png)
        self.btn_map_csv = QPushButton("Map CSV…")
        self.btn_map_csv.clicked.connect(self.save_map_csv)
        self._peak_set = False                  # a peak was suggested or typed already
        self._pixel: int | None = None          # pixel the user clicked, None = the highest
        self._map_cells: tuple | None = None    # cell edges and pixel numbers on screen

        self.btn_prev = QPushButton("◀")
        self.btn_next = QPushButton("▶")
        for btn, step, tip in (
            (self.btn_prev, -1, "Previous file (Alt+Left)"),
            (self.btn_next, 1, "Next file (Alt+Right)"),
        ):
            btn.setObjectName("small")
            btn.setToolTip(tip)
            btn.setAccessibleName(tip)
            btn.setEnabled(False)
            btn.clicked.connect(lambda _=False, k=step: self._step_file(k))
        QShortcut(QKeySequence("Alt+Left"), self, lambda: self._step_file(-1))
        QShortcut(QKeySequence("Alt+Right"), self, lambda: self._step_file(1))
        self.lbl_nav = QLabel("")

        self.btn_save = QPushButton("Save corrected CSV…")
        self.btn_save.clicked.connect(self.save_corrected)
        self.btn_save.setEnabled(False)

        self.btn_save_all = QPushButton("Save all files…")
        self.btn_save_all.setToolTip("Correct every file with the current settings and save them.")
        self.btn_save_all.clicked.connect(self.save_all)
        self.btn_save_all.setEnabled(False)

        def form(*rows) -> QFormLayout:
            f = QFormLayout()
            f.setVerticalSpacing(8)
            for row in rows:
                f.addRow(*row) if isinstance(row, tuple) else f.addRow(row)
            return f

        params = form(
            self.chk_despike,
            ("Algorithm", self.cmb_algo),
            ("λ (smoothness)", self.spn_lam),
        )
        # Rarely changed settings stay folded until their title is clicked.
        self.fold_more = FoldSection("More settings", form(
            ("spike thr", self.spn_spike),
            ("spike win", self.spn_spwin),
            ("p (asymmetry)", self.spn_p),
            ("max iter", self.spn_iter),
            self.chk_live,
        ))
        self.fold_view = FoldSection("View", form(
            ("Spectrum", self.cmb_spec),
            self.chk_show_baseline,
            self.chk_show_mean,
        ))
        self.fold_stack = FoldSection("Stack", form(
            self.chk_stack,
            ("Stack gap", self.spn_gap),
        ))
        map_save = QHBoxLayout()
        map_save.setSpacing(8)
        map_save.addWidget(self.btn_map_png)
        map_save.addWidget(self.btn_map_csv)
        self.fold_map = FoldSection("Map", form(
            self.chk_map,
            ("Peak (cm⁻¹)", self.spn_peak),
            ("Range (cm⁻¹)", self.spn_half),
            ("Value", self.cmb_value),
            map_save,
        ))
        self.fold_map.header.setChecked(True)
        self.fold_map.hide()                    # only for mapping files
        more = (self.spn_spike, self.spn_spwin, self.spn_p, self.spn_iter)
        self._more_defaults = [w.value() for w in more]

        def mark_changed() -> None:
            changed = [w.value() for w in more] != self._more_defaults
            self.fold_more.header.setText("More settings (changed)" if changed else "More settings")

        for w in more:
            w.valueChanged.connect(mark_changed)

        file_row = QHBoxLayout()
        file_row.addWidget(self.lbl_file, 1)
        file_row.addWidget(self.btn_remove)

        left = QVBoxLayout()
        left.setContentsMargins(18, 18, 18, 8)
        left.setSpacing(8)
        left.addWidget(self.btn_open)
        left.addWidget(self.lst_files)
        left.addLayout(file_row)
        left.addSpacing(4)
        left.addWidget(_section("Baseline parameters"))
        left.addLayout(params)
        left.addSpacing(4)
        left.addWidget(self.btn_apply)
        left.addSpacing(6)
        folds = QVBoxLayout()
        folds.setSpacing(0)
        for fold in (self.fold_map, self.fold_more, self.fold_view, self.fold_stack):
            folds.addWidget(fold)
        left.addLayout(folds)
        left.addStretch(1)

        # The settings scroll on short screens; the save buttons stay in view.
        settings = QWidget()
        settings.setObjectName("settings")
        settings.setLayout(left)
        scroll = QScrollArea()
        scroll.setWidget(settings)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        save_box = QVBoxLayout()
        save_box.setContentsMargins(18, 6, 18, 14)
        save_box.setSpacing(8)
        save_box.addWidget(self.btn_save)
        save_box.addWidget(self.btn_save_stack)   # replaces the button above in stack view
        self.btn_save_stack.hide()
        save_box.addWidget(self.btn_save_all)

        left_widget = QWidget()
        side = QVBoxLayout(left_widget)
        side.setContentsMargins(0, 0, 1, 0)   # leave the divider line visible
        side.setSpacing(0)
        side.addWidget(scroll, 1)
        side.addLayout(save_box)
        left_widget.setObjectName("sidebar")
        left_widget.setFixedWidth(320)
        left_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

        self.fig = Figure(figsize=(8, 6), constrained_layout=True)
        self.fig.get_layout_engine().set(h_pad=0.06)
        grid = self.fig.add_gridspec(2, 1)
        self.ax_raw = self.fig.add_subplot(grid[0])
        self.ax_cor = self.fig.add_subplot(grid[1], sharex=self.ax_raw)
        self.ax_stack = self.fig.add_subplot(grid[:])   # takes the whole area when shown
        self.ax_stack.set_visible(False)
        map_rows = self.fig.add_gridspec(2, 1, height_ratios=[1.7, 1])
        self.ax_map = self.fig.add_subplot(map_rows[0])
        self.ax_pix = self.fig.add_subplot(map_rows[1])
        self.ax_map.set_visible(False)
        self.ax_pix.set_visible(False)
        self.canvas = FigureCanvas(self.fig)
        self.canvas.mpl_connect("button_press_event", self._map_clicked)
        self.toolbar = NavToolbar(self.canvas, self)
        self.toolbar.setIconSize(QSize(18, 18))

        plot_widget = QWidget()
        plot_widget.setObjectName("plotPanel")
        plot_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        pv = QVBoxLayout(plot_widget)
        pv.setContentsMargins(14, 10, 14, 10)
        top = QHBoxLayout()
        top.addWidget(self.toolbar, 1)
        top.addWidget(self.lbl_nav)
        top.addWidget(self.btn_prev)
        top.addWidget(self.btn_next)
        pv.addLayout(top)
        pv.addWidget(self.canvas)

        central = QWidget()
        row = QHBoxLayout(central)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(left_widget)
        row.addWidget(plot_widget, 1)
        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())

        self._algo_changed(self.cmb_algo.currentText())
        self._despike_toggled(self.chk_despike.isChecked())
        self._update_plot()

    def _algo_changed(self, name: str) -> None:
        self.spn_p.setEnabled(name == "ALS")
        self._schedule_preview()

    def _despike_toggled(self, on: bool) -> None:
        self.spn_spike.setEnabled(on)
        self.spn_spwin.setEnabled(on)
        self._schedule_preview()

    def _params(self) -> FitParams:
        return FitParams(
            despike=self.chk_despike.isChecked(),
            threshold=float(self.spn_spike.value()),
            window=int(self.spn_spwin.value()),
            algo=self.cmb_algo.currentText(),
            lam=float(self.spn_lam.value()),
            p=float(self.spn_p.value()),
            max_iter=int(self.spn_iter.value()),
        )

    def _shown(self) -> list[Dataset]:
        """Files the current view needs a fit for."""
        return self.files if self.chk_stack.isChecked() else [self.ds]

    def _is_live(self) -> bool:
        n = sum(len(d.spec_cols) for d in self._shown())
        return self.chk_live.isChecked() and n <= LIVE_MAX_SPECTRA

    def _stack_ready(self) -> bool:
        prm = self._params()
        return bool(self.files) and all(d.fit_params == prm for d in self.files)

    def _step_file(self, step: int) -> None:
        row = self.lst_files.currentRow() + step
        if not self.chk_stack.isChecked() and 0 <= row < len(self.files):
            self.lst_files.setCurrentRow(row)

    def _view(self) -> str:
        if self.chk_stack.isChecked():
            return "stack"
        if self.chk_map.isChecked() and self.ds is not None and self.ds.meta is not None:
            return "map"
        return "spectra"

    def _sync_view(self) -> None:
        """Show the plots and settings that belong to the current view."""
        view = self._view()
        shown = {"stack": (self.ax_stack,), "map": (self.ax_map, self.ax_pix),
                 "spectra": (self.ax_raw, self.ax_cor)}[view]
        for ax in (self.ax_raw, self.ax_cor, self.ax_stack, self.ax_map, self.ax_pix):
            ax.set_visible(ax in shown)
        self.toolbar.update()
        self.spn_gap.setEnabled(view == "stack")
        self.btn_save.setVisible(view != "stack")
        self.btn_save_stack.setVisible(view == "stack")
        for w in (self.cmb_spec, self.chk_show_baseline, self.chk_show_mean):
            w.setEnabled(view == "spectra")
        for w in (self.spn_peak, self.spn_half, self.cmb_value):
            w.setEnabled(view == "map")

    def _map_toggled(self, on: bool) -> None:
        if on and self.chk_stack.isChecked():
            self.chk_stack.setChecked(False)
        self._sync_view()
        self._sync_buttons()
        self._update_plot()

    def _stack_toggled(self, on: bool) -> None:
        if on:
            self.chk_map.setChecked(False)
        self._sync_view()
        if self.ds is not None and self._is_live():
            self._fit_current(quiet=True)
        else:
            self._sync_buttons()
            self._update_plot()

    def _is_stale(self) -> bool:
        """True when the settings changed after the shown fit was made."""
        return self.ds.corrected is not None and self.ds.fit_params != self._params()

    def _schedule_preview(self) -> None:
        """Queue a debounced refresh after a setting changed."""
        if self.ds is None:
            return
        self._sync_buttons()
        self._preview_timer.start()

    def _refresh_preview(self) -> None:
        if self.ds is None:
            return
        if self._is_live():
            self._fit_current(quiet=True)
            return
        self._update_plot()
        if self._is_stale() or (self.chk_stack.isChecked() and not self._stack_ready()):
            self.statusBar().showMessage("Settings changed. Press Apply baseline to refit", 4000)

    def _sync_buttons(self) -> None:
        has = self.ds is not None
        self.btn_apply.setEnabled(has)
        self.btn_remove.setEnabled(has)
        self.btn_save_all.setEnabled(has)
        # never offer to save a fit that does not match the settings on screen
        self.btn_save.setEnabled(has and self.ds.corrected is not None and not self._is_stale())
        stack = self.chk_stack.isChecked()
        self.btn_save_stack.setEnabled(stack and self._stack_ready())
        for btn in (self.btn_map_png, self.btn_map_csv):
            btn.setEnabled(self.btn_save.isEnabled() and self._view() == "map")
        row = self.lst_files.currentRow()
        self.btn_prev.setEnabled(has and not stack and row > 0)
        self.btn_next.setEnabled(has and not stack and row < len(self.files) - 1)
        if not has:
            self.lbl_nav.setText("")
        elif stack:
            self.lbl_nav.setText(f"{len(self.files)} files")
        else:
            self.lbl_nav.setText(f"{short_name(self.ds.path.name)}  ({row + 1} / {len(self.files)})")

    def open_files(self) -> None:
        start = self.ds.path.parent if self.ds is not None else Path.cwd()
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Open SERS data (select one or more files)",
            str(start),
            "Raman data (*.txt *.csv);;Text files (*.txt);;CSV files (*.csv);;All files (*)",
        )
        if paths:
            self.load_paths([Path(p) for p in paths])

    def load_paths(self, paths: list[Path]) -> None:
        """Add files to the list. A file that is already listed is read again."""
        errors = []
        first = None
        for path in paths:
            try:
                ds = Dataset(path, *load_sers_file(path))
            except Exception as e:
                errors.append(f"{path.name}: {e}")
                continue
            row = next((i for i, d in enumerate(self.files) if d.path == path), None)
            if row is None:
                self.files.append(ds)
                row = len(self.files) - 1
                self.lst_files.blockSignals(True)
                self.lst_files.addItem(path.name)
                self.lst_files.item(row).setToolTip(str(path))
                self.lst_files.blockSignals(False)
            else:
                self.files[row] = ds
            if first is None:
                first = row
        if first is not None:
            self.lst_files.blockSignals(True)
            self.lst_files.setCurrentRow(first)
            self.lst_files.blockSignals(False)
            self._select_file(first)
        if errors:
            QMessageBox.critical(self, "Load error", "\n".join(errors))

    def remove_file(self) -> None:
        row = self.lst_files.currentRow()
        if row < 0:
            return
        self.lst_files.blockSignals(True)
        self.lst_files.takeItem(row)
        del self.files[row]
        row = min(row, len(self.files) - 1)
        self.lst_files.setCurrentRow(row)
        self.lst_files.blockSignals(False)
        self._select_file(row)

    def _select_file(self, row: int) -> None:
        self._preview_timer.stop()
        self.ds = self.files[row] if 0 <= row < len(self.files) else None

        self.cmb_spec.blockSignals(True)
        self.cmb_spec.clear()
        self.cmb_spec.addItem("All overlay")
        # Avoid populating one entry per pixel for large mappings — the combo
        # becomes useless and slow. Cap individual entries; "All overlay" still
        # works, and the user can plot the mean.
        if self.ds is not None and len(self.ds.spec_cols) <= 200:
            self.cmb_spec.addItems(self.ds.spec_cols)
        self.cmb_spec.blockSignals(False)

        self._pixel = None
        self.fold_map.setVisible(self.ds is not None and self.ds.meta is not None)
        # a new file starts unzoomed
        for ax in (self.ax_raw, self.ax_cor, self.ax_stack, self.ax_pix):
            ax.autoscale(True)
        self._sync_view()

        if self.ds is None:
            self.lbl_file.setText("(no file loaded)")
        else:
            kind = "mapping" if self.ds.meta is not None else "stack"
            self.lbl_file.setText(f"{len(self.ds.df)} pts × {len(self.ds.spec_cols)} {kind}")
            if self._is_live():
                self._fit_current(quiet=True)
                return
        self._sync_buttons()
        self._update_plot()

    def apply_baseline(self) -> None:
        if self.ds is not None:
            self._fit_current(quiet=False)

    def _fit_current(self, quiet: bool) -> None:
        """Fit the shown file. quiet: report errors in the status bar, not a dialog."""
        self._preview_timer.stop()
        prm = self._params()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        errors = []
        for ds in self._shown():
            try:
                ds.fit(prm)
            except Exception as e:
                errors.append(f"{ds.path.name}: {e}")
        QApplication.restoreOverrideCursor()
        error = "\n".join(errors) or None
        self._sync_buttons()
        self._update_plot()
        if error is not None:
            self.statusBar().showMessage(f"Baseline fit failed: {error}", 8000)
            if not quiet:
                QMessageBox.critical(self, "Baseline error", error)
            return
        spike_msg = "despike on, " if prm.despike else ""
        self.statusBar().showMessage(
            f"{prm.algo} applied  ({spike_msg}λ={prm.lam:g}, p={prm.p:g}, iter≤{prm.max_iter})", 6000
        )

    def _update_plot(self) -> None:
        # keep a zoom made with the toolbar while settings change
        view = self._view()
        axes = {"stack": [self.ax_stack], "map": [self.ax_pix],
                "spectra": [self.ax_raw, self.ax_cor]}[view]
        xlim = None if axes[0].get_autoscalex_on() else axes[0].get_xlim()
        ylims = [(ax, ax.get_ylim()) for ax in axes if not ax.get_autoscaley_on()]
        if view == "stack":
            self._draw_stack()
        elif view == "map":
            self._draw_map()
        else:
            self._draw_axes()
        if xlim is not None:
            axes[0].set_xlim(xlim)
        for ax, ylim in ylims:
            ax.set_ylim(ylim)
        self.canvas.draw_idle()

    @staticmethod
    def _label_box(ax, name: str, note: str = "", room: float = 0.14) -> None:
        """Write the plot's name inside its box, top left, with room above the data."""
        if ax.get_autoscaley_on():
            lo, hi = ax.get_ylim()
            ax.set_ylim(lo, hi + room * (hi - lo), auto=True)
        ax.annotate(name, (0, 1), xytext=(10, -10), xycoords="axes fraction",
                    textcoords="offset points", va="top", fontsize=14)
        if note:
            ax.annotate(note, (0, 1), xytext=(10, -30), xycoords="axes fraction",
                        textcoords="offset points", va="top", fontsize=11, color=GRAY)

    def _draw_stack(self) -> None:
        ax = self.ax_stack
        ax.clear()
        ax.set_xlabel("Wavenumber (cm$^{-1}$)")
        ax.set_ylabel("Intensity (a.u.)")
        files = [d for d in self.files if d.corrected is not None]
        note = "press Apply baseline" if self.files and not self._stack_ready() else ""
        if not files:
            self._label_box(ax, "STACK", note)
            return
        _, curves = stack_table(files, self.spn_gap.value())
        spread = self.spn_gap.value() >= 10 and len(curves) <= 25
        for (name, wn, y), color in zip(curves, series_colors(len(curves))):
            ax.plot(wn, y, lw=1.0, color=color, label=short_name(name))
            if spread:
                end = y[np.argmax(wn)]
                ax.text(1.01, end, short_name(name), color=color, fontsize=11, va="center",
                        transform=ax.get_yaxis_transform())
        if not spread and len(curves) <= 25:
            ax.legend(loc="upper right")
        self._label_box(ax, "STACK", note)

    def _map_values(self) -> tuple[np.ndarray, str]:
        """Value of every pixel in the shown map, and what the value is."""
        wn = self.ds.df["wavenumber"].to_numpy(dtype=float)
        peak, half = self.spn_peak.value(), self.spn_half.value()
        area = self.cmb_value.currentText() == "Area"
        kind = "Area" if area else "Intensity"
        label = f"{kind} at {peak:g} ± {half:g} cm$^{{-1}}$" + ("" if area else " (a.u.)")
        return map_values(wn, self.ds.corrected, peak, half, area), label

    def _suggest_peak(self) -> None:
        """Start at the strongest peak of the mean spectrum; later the user's peak stays."""
        if self._peak_set or self.ds.corrected is None:
            return
        wn = self.ds.df["wavenumber"].to_numpy(dtype=float)
        self.spn_peak.blockSignals(True)
        self.spn_peak.setValue(float(wn[np.argmax(self.ds.corrected.mean(axis=1))]))
        self.spn_peak.blockSignals(False)
        self._peak_set = True

    def _draw_map(self) -> None:
        self.ax_map.clear()
        self.ax_pix.clear()
        self._map_cells = None
        self.ax_map.set_title("MAP", loc="left", fontsize=14)
        self.ax_pix.set_xlabel("Wavenumber (cm$^{-1}$)")
        self.ax_pix.set_ylabel("Intensity (a.u.)")
        if self.ds.corrected is None:
            self._label_box(self.ax_pix, "CORRECTED", "press Apply baseline")
            return
        self._suggest_peak()
        values, label = self._map_values()
        try:
            self._map_cells = draw_map(self.ax_map, self.ds.meta, values, label)
        except ValueError as e:
            self.ax_map.text(0.5, 0.5, f"No map: {e}", ha="center", transform=self.ax_map.transAxes)
            self._label_box(self.ax_pix, "CORRECTED")
            return
        i = int(np.argmax(values)) if self._pixel is None else self._pixel
        xe, ye, index = self._map_cells
        cell = np.argwhere(index == i)
        if len(cell):
            r, c = cell[0]
            for color, width in (("white", 4), (INK, 1.5)):     # visible on light and dark cells
                self.ax_map.plot(xe[[c, c + 1, c + 1, c, c]], ye[[r, r, r + 1, r + 1, r]],
                                 color=color, lw=width, clip_on=False, scalex=False, scaley=False)
        wn = self.ds.df["wavenumber"].to_numpy(dtype=float)
        used = wn[peak_window(wn, self.spn_peak.value(), self.spn_half.value())]
        self.ax_pix.axvspan(used.min(), used.max(), color=SAND, alpha=0.4, lw=0)
        self.ax_pix.plot(wn, self.ds.corrected[:, i], lw=1.0, color=BROWN)
        x, y = self.ds.meta.xy[i]
        note = f"X {x:g}, Y {y:g}, value {values[i]:.4g}"
        if self._is_stale():
            note = "press Apply baseline"
        self._label_box(self.ax_pix, "CORRECTED", note, room=0.4)

    def _map_clicked(self, event) -> None:
        """Show the spectrum of the clicked pixel (not while zooming or panning)."""
        if event.inaxes is not self.ax_map or self._map_cells is None or self.toolbar.mode:
            return
        xe, ye, index = self._map_cells
        c = int(np.searchsorted(xe, event.xdata)) - 1
        r = int(np.searchsorted(ye, event.ydata)) - 1
        if 0 <= r < index.shape[0] and 0 <= c < index.shape[1] and index[r, c] >= 0:
            self._pixel = int(index[r, c])
            self._update_plot()

    def _draw_axes(self) -> None:
        self.ax_raw.clear()
        self.ax_cor.clear()

        if self.ds is None:
            self._label_box(self.ax_raw, "RAW")
            self._label_box(self.ax_cor, "CORRECTED")
            self._format_axes()
            return

        wn = self.ds.df["wavenumber"].to_numpy()
        Y = self.ds.df[self.ds.spec_cols].to_numpy(dtype=float)
        idx = self.cmb_spec.currentIndex()
        show_b = self.chk_show_baseline.isChecked()
        show_m = self.chk_show_mean.isChecked()

        raw_note = cor_note = ""
        if idx <= 0:
            colors = series_colors(len(self.ds.spec_cols))
            raw_note = draw_lines(self.ax_raw, wn, Y, linewidths=0.9, alpha=0.8, colors=colors)
            if self.ds.baselines is not None and show_b:
                draw_lines(self.ax_raw, wn, self.ds.baselines, linewidths=0.9,
                           linestyles="--", alpha=0.6, colors=INK)
            if self.ds.corrected is not None:
                if show_m:
                    mean = self.ds.corrected.mean(axis=1)
                    n = self.ds.corrected.shape[1]
                    sd = self.ds.corrected.std(axis=1, ddof=1) if n > 1 else np.zeros_like(mean)
                    self.ax_cor.fill_between(wn, mean - sd, mean + sd, alpha=0.25, lw=0, color=BROWN, label="±1 sd")
                    self.ax_cor.plot(wn, mean, lw=1.2, color=BROWN, label="mean")
                    self.ax_cor.legend(loc="upper right")
                else:
                    cor_note = draw_lines(self.ax_cor, wn, self.ds.corrected, linewidths=0.9,
                                          alpha=0.8, colors=colors)
        else:
            i = idx - 1
            c = self.ds.spec_cols[i]
            self.ax_raw.plot(wn, Y[:, i], lw=1.0, label=f"raw {c}", color=GRAY)
            if self.ds.baselines is not None and show_b:
                self.ax_raw.plot(wn, self.ds.baselines[:, i], lw=1.2, ls="--", color=INK, label="baseline")
            self.ax_raw.legend(loc="upper right")
            if self.ds.corrected is not None:
                self.ax_cor.plot(wn, self.ds.corrected[:, i], lw=1.0, color=BROWN, label=f"corrected {c}")
                self.ax_cor.legend(loc="upper right")

        stale = self.ds.corrected is None or self._is_stale()
        self._label_box(self.ax_raw, "RAW", raw_note)
        self._label_box(self.ax_cor, "CORRECTED", "press Apply baseline" if stale else cor_note)
        self._format_axes()

    def _format_axes(self) -> None:
        for ax in (self.ax_raw, self.ax_cor):
            ax.set_ylabel("Intensity (a.u.)")
        # Both plots share the x axis, so only the lower one needs numbers and a label.
        self.ax_raw.tick_params(labelbottom=False)
        self.ax_cor.set_xlabel("Wavenumber (cm$^{-1}$)")

    def save_corrected(self) -> None:
        if self.ds is None or self.ds.corrected is None or self._is_stale():
            return
        default = self.ds.path.with_name(output_names([self.ds.path])[0])
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Save corrected CSV", str(default), "CSV (*.csv)"
        )
        if not path_str:
            return
        try:
            self.ds.save(path_str)
        except Exception as e:
            QMessageBox.critical(self, "Save error", save_error_text(e, path_str))
            return
        self.statusBar().showMessage(f"Saved {Path(path_str).name}", 6000)

    def _ask_map_path(self, ext: str) -> str:
        peak = f"{self.spn_peak.value():g}"
        default = self.ds.path.with_name(f"{self.ds.path.stem}_map_{peak}.{ext}")
        path, _ = QFileDialog.getSaveFileName(
            self, f"Save map {ext.upper()}", str(default), f"{ext.upper()} (*.{ext})"
        )
        return path

    def _save_map(self, ext: str, write) -> None:
        if self._view() != "map" or self.ds.corrected is None or self._is_stale():
            return
        path = self._ask_map_path(ext)
        if not path:
            return
        try:
            write(path)
        except Exception as e:
            QMessageBox.critical(self, "Save error", save_error_text(e, path))
            return
        self.statusBar().showMessage(f"Saved {Path(path).name}", 6000)

    def save_map_png(self) -> None:
        """Save the map alone, without the pixel spectrum or the selection frame."""
        def write(path: str) -> None:
            fig = Figure(figsize=(6, 5), constrained_layout=True)
            draw_map(fig.add_subplot(), self.ds.meta, *self._map_values())
            fig.savefig(path, format="png", bbox_inches="tight")
        self._save_map("png", write)

    def save_map_csv(self) -> None:
        """Save X, Y and the mapped value, one row per pixel."""
        def write(path: str) -> None:
            peak, half = self.spn_peak.value(), self.spn_half.value()
            kind = self.cmb_value.currentText().lower()
            pd.DataFrame({
                "X": self.ds.meta.xy[:, 0], "Y": self.ds.meta.xy[:, 1],
                f"{kind}_{peak:g}_pm{half:g}": self._map_values()[0],
            }).to_csv(path, index=False)
        self._save_map("csv", write)

    def save_all(self) -> None:
        """Correct every listed file with the current settings and save to one folder."""
        if not self.files:
            return
        folder = QFileDialog.getExistingDirectory(
            self, "Choose a folder for the corrected files", str(self.ds.path.parent)
        )
        if not folder:
            return
        targets = [Path(folder) / n for n in output_names([d.path for d in self.files])]
        existing = [t.name for t in targets if t.exists()]
        if existing:
            shown = "\n".join(existing[:10]) + ("\n…" if len(existing) > 10 else "")
            answer = QMessageBox.question(
                self, "Overwrite files?", f"{len(existing)} file(s) already exist:\n{shown}"
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        prm = self._params()
        errors = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for i, (ds, target) in enumerate(zip(self.files, targets), 1):
                self.statusBar().showMessage(f"Saving {i}/{len(targets)}: {ds.path.name}")
                self.statusBar().repaint()
                try:
                    ds.fit(prm)
                    ds.save(target)
                except Exception as e:
                    errors.append(f"{ds.path.name}: {save_error_text(e, target)}")
        finally:
            QApplication.restoreOverrideCursor()
        self._sync_buttons()
        self._update_plot()
        self.statusBar().showMessage(
            f"Saved {len(targets) - len(errors)} of {len(targets)} files to {folder}", 8000
        )
        if errors:
            QMessageBox.critical(self, "Save error", "\n".join(errors))

    def save_stack(self) -> None:
        """Save the stacked view: mean spectra as they are, and with the offset."""
        if not self._stack_ready():
            return
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Save stack CSV", str(self.ds.path.with_name("stack_corrected.csv")), "CSV (*.csv)"
        )
        if not path_str:
            return
        try:
            table, _ = stack_table(self.files, self.spn_gap.value())
            table.to_csv(path_str, index=False, encoding="utf-8-sig")
        except Exception as e:
            QMessageBox.critical(self, "Save error", save_error_text(e, path_str))
            return
        self.statusBar().showMessage(f"Saved {Path(path_str).name}", 6000)


def _show_unexpected(kind, value, tb) -> None:
    """Without this an unexpected error in a button handler closes the app."""
    QApplication.restoreOverrideCursor()
    QMessageBox.critical(None, "Unexpected error", f"{kind.__name__}: {value}")


def main() -> None:
    app = QApplication(sys.argv)
    apply_theme(app)
    sys.excepthook = _show_unexpected
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
