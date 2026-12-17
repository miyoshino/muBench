"""
exp3（呼び出し回数 3〜9 回）の結果を「点＋回帰直線」で描く（plot_exp3.py の別版）。

  横軸：呼び出し回数、縦軸：E2E の中央値（ms）。
  点が測った中央値、縦の幅は p10〜p90。線は最小二乗法で当てはめた直線で、
  凡例に傾き（1回あたりの増え方）を書く。測った点どうしは線でつながない。

使い方（run_exp.sh で exp3 を each で測った結果のフォルダを渡す）:
  python3 netblocks/plot_exp3_fit.py ../results/2026121204_10000 [フォントのファイル]
  → 同じフォルダに exp3-calls-fit.png と exp3-calls-fit.pdf を書く

フォントは、2つ目の引数で渡したファイル → 游ゴシック（WSL から見た Windows のフォント）
→ 入っている日本語フォント、の順に探して使う。
"""
import csv
import os
import sys

import matplotlib
matplotlib.use("Agg")              # 画面なしで描く
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.legend_handler import HandlerTuple   # 凡例で線と印を重ねる
import numpy as np

# ---- フォント ----
# 游ゴシックは Windows のフォント。WSL からは /mnt/c/Windows/Fonts に見える。
# 太さ違いのファイルがあり、R = Regular、M = Medium（少し太い。小さい図でも読みやすい）。
YU_GOTHIC = ["/mnt/c/Windows/Fonts/YuGothM.ttc", "/mnt/c/Windows/Fonts/YuGothR.ttc"]


def ttc_to_ttf(path):
    """.ttc（複数のフォントを1つにまとめたファイル）から1つ目を .ttf として取り出す。
    matplotlib は .ttc のままだと PDF に埋め込めないため。取り出した物は ~/.cache に置いて使い回す。"""
    from fontTools.ttLib import TTCollection
    out = os.path.expanduser(f"~/.cache/plot_fonts/{os.path.basename(path)[:-4]}.ttf")
    if not os.path.exists(out):
        os.makedirs(os.path.dirname(out), exist_ok=True)
        TTCollection(path).fonts[0].save(out)
    return out


def use_font_file(path):
    """フォントのファイルを matplotlib に登録して、全体のフォントにする。"""
    if path.lower().endswith(".ttc"):
        path = ttc_to_ttf(path)
    font_manager.fontManager.addfont(path)
    plt.rcParams["font.family"] = font_manager.FontProperties(fname=path).get_name()


if len(sys.argv) > 2:                                   # 1. 引数で渡されたファイル
    use_font_file(sys.argv[2])
elif any(os.path.exists(p) for p in YU_GOTHIC):         # 2. 游ゴシック
    use_font_file(next(p for p in YU_GOTHIC if os.path.exists(p)))
else:                                                   # 3. 入っている日本語フォント
    installed = {f.name for f in font_manager.fontManager.ttflist}
    for name in ("Noto Sans CJK JP", "Noto Sans JP", "IPAexGothic", "IPAGothic", "TakaoPGothic"):
        if name in installed:
            plt.rcParams["font.family"] = name
            break
print("font:", plt.rcParams["font.family"])

plt.rcParams["pdf.fonttype"] = 42      # PDF にフォントを埋め込む
plt.rcParams["font.size"] = 11          # 全体の基準の大きさ（pt）
plt.rcParams["axes.labelsize"] = 11     # 軸の名前
plt.rcParams["xtick.labelsize"] = 10    # 目盛りの数字
plt.rcParams["ytick.labelsize"] = 10
plt.rcParams["legend.fontsize"] = 10    # 凡例

# トレース → 呼び出し回数（netblocks/README.md の exp3 の表）
CALLS = {"00004": 3, "00007": 4, "00031": 5, "00008": 6, "00153": 7, "00001": 8, "00289": 9}

# 版の名前・色・印の形（plot_exp3.py と同じ）
MODES = [("nb", "提案法", "#FF4B00", "o"),
         ("grpc", "gRPC", "#005AFF", "s"),
         ("rest", "REST", "#03AF7A", "^")]

folder = sys.argv[1]
fig, ax = plt.subplots(figsize=(5.5, 3.6))
handles, labels = [], []                # 凡例に出す見本と名前

for mode, label, color, marker in MODES:
    xs, p50, p10, p90 = [], [], [], []
    for trace, calls in sorted(CALLS.items(), key=lambda kv: kv[1]):
        with open(f"{folder}/exp3-{mode}-trace{trace}.csv") as f:
            ms = np.array([float(row["ms"]) for row in csv.DictReader(f)])
        xs.append(calls)
        p10.append(np.percentile(ms, 10))
        p50.append(np.percentile(ms, 50))
        p90.append(np.percentile(ms, 90))
    xs, p50 = np.array(xs), np.array(p50)

    slope, intercept = np.polyfit(xs, p50, 1)          # 直線を当てはめる（傾き = 1回あたりの増え方）
    # 点だけ描く（linestyle="none" で点どうしをつながない）
    points = ax.errorbar(xs, p50, yerr=[p50 - np.array(p10), np.array(p90) - p50],
                         color=color, marker=marker, markersize=4, linestyle="none", capsize=3)
    # 回帰直線（破線）
    line, = ax.plot(xs, slope * xs + intercept, color=color, linewidth=1.5, linestyle="--")
    # 凡例には「破線」と「印（と縦線）」を重ねた見本を1つ出す
    handles.append((line, points))
    labels.append(f"{label}（{slope:.2f} ms/回）")

ax.set_xlabel("1リクエストあたりのサービス間呼び出し回数")
ax.set_ylabel("エンドツーエンド遅延の中央値（ms）")
ax.set_xticks(list(CALLS.values()))
ax.set_ylim(bottom=0)
ax.grid(axis="y", color="#e0e0e0", linewidth=0.8)    # 目盛りの線は薄く
ax.set_axisbelow(True)
for side in ("top", "right"):
    ax.spines[side].set_visible(False)
# (線, 点) の組を重ねて描くには HandlerTuple を使う
ax.legend(handles, labels, handler_map={tuple: HandlerTuple(ndivide=None)},
          frameon=False, loc="upper left")
fig.tight_layout()

for ext in ("png", "pdf"):
    fig.savefig(f"{folder}/exp3-calls-fit.{ext}", dpi=200)
print(f"wrote {folder}/exp3-calls-fit.png and .pdf")
