"""Write Korean experiment summaries from the computed outputs."""

from pathlib import Path

from .settings import Settings


def chemistry_lines(rows: list[dict], activation_ev: float) -> list[str]:
    base = {row["history"]: row for row in rows if row["activation_ev"] == activation_ev}
    steady = base["constant"]["aging_equivalent_s"]
    varied = base["single_change"]["aging_equivalent_s"]
    labels = {"constant": "일정 온도", "single_change": "한 번 변화", "repeated_changes": "반복 변화"}
    lines = [
        "## 동일 평균 온도에서의 상대 열화량",
        "",
        f"기준 활성화 에너지 {activation_ev:g} eV에서 세 온도 이력의 평균은 모두 60 °C였습니다. "
        f"일정 온도의 누적 열화량은 기준 온도 등가 {steady / 60:.2f}분, "
        f"50 °C와 70 °C를 오간 조건은 {varied / 60:.2f}분이었습니다. "
        "두 변동 조건은 각 온도에 머문 시간이 같아 누적 모델에서 같은 결과를 보입니다.",
        "",
        "| 활성화 에너지 (eV) | 온도 이력 | 평균 온도 (°C) | 기준 온도 등가 분 |",
        "|---:|---|---:|---:|",
    ]
    lines.extend(
        f'| {row["activation_ev"]:g} | {labels[row["history"]]} | {row["mean_c"]:.1f} | '
        f'{row["aging_equivalent_s"] / 60:.2f} |' for row in rows
    )
    return lines


def write_chemistry_report(out: Path, rows: list[dict], activation_ev: float) -> None:
    lines = ["# 아레니우스 온도 이력 실험", "", *chemistry_lines(rows, activation_ev)]
    (out / "analysis.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_report(
    out: Path, chemistry: list[dict], summaries: list[dict], matches: list[dict], settings: Settings,
    aging_matches: list[dict],
) -> None:
    lines = ["# 상대 열화량과 가상 냉각 비교", "", *chemistry_lines(chemistry, settings.aging.activation_ev)]
    lines.extend([
        "",
        "## 시나리오별 가상 냉각 결과",
        "",
        "비용은 상한을 지킨 결과 중 공통 평가 가중치로 비교했습니다. "
        "팬 에너지는 세제곱 식을 이용한 추정치이며 열화량은 기준 온도 등가 시간입니다.",
        "",
        "| 부하 | 가장 낮은 비용을 낸 기본 조건 | 비용 | 팬 에너지 (Wh) | 등가 열화 (분) | 상한 준수 건수 |",
        "|---|---|---:|---:|---:|---:|",
    ])
    for scenario in dict.fromkeys(row["scenario"] for row in summaries):
        base = [row for row in summaries if row["scenario"] == scenario and row["group"] == "base"]
        feasible = [row for row in base if row["limit_ok"]]
        if feasible:
            best = min(feasible, key=lambda row: row["cost"])
            label = {
                "fixed": f'고정 RPM {best["fixed_rpm_ratio"]:.0%}' if best["fixed_rpm_ratio"] is not None else "",
                "temperature": "온도 기반",
                "predictive": f'예측 {best["horizon_s"]}초',
            }[best["policy"]]
            lines.append(
                f'| {scenario} | {label} | {best["cost"]:.4f} | {best["fan_wh"]:.4f} | '
                f'{best["aging_equivalent_s"] / 60:.2f} | {len(feasible)}/{len(base)} |'
            )
        else:
            lines.append(f"| {scenario} | 상한을 지킨 조건 없음 | — | — | — | 0/{len(base)} |")
    lines.extend([
        "",
        "## 예측 시간에 따른 결과",
        "",
        "| 부하 | 예측 시간 (초) | 최고 온도 (°C) | 등가 열화 (분) | 팬 에너지 (Wh) | 상한 준수 |",
        "|---|---:|---:|---:|---:|---|",
    ])
    for row in summaries:
        if row["group"] == "base" and row["policy"] == "predictive":
            limit = "준수" if row["limit_ok"] else "초과"
            lines.append(
                f'| {row["scenario"]} | {row["horizon_s"]} | {row["peak_c"]:.2f} | '
                f'{row["aging_equivalent_s"] / 60:.2f} | {row["fan_wh"]:.4f} | {limit} |'
            )
    paired = [row for row in matches if row["group"] == "base" and row["status"] == "matched"]
    lower = sum(row["aging_difference_s"] < -1e-6 for row in paired)
    higher = sum(row["aging_difference_s"] > 1e-6 for row in paired)
    total_base = sum(row["group"] == "base" for row in matches)
    aging_pairs = [row for row in aging_matches if row["status"] == "matched"]
    less_energy = sum(row["fan_wh_difference"] < -1e-6 for row in aging_pairs)
    more_energy = sum(row["fan_wh_difference"] > 1e-6 for row in aging_pairs)
    lines.extend([
        "",
        "## 같은 팬 에너지에서의 비교",
        "",
        f"같은 팬 에너지 조건을 충족한 기본 비교는 {len(paired)}/{total_base}건입니다. "
        f"그중 가변 냉각의 상대 열화량은 고정 냉각 대비 {lower}건에서 작았고 "
        f"{higher}건에서 컸으며 {len(paired) - lower - higher}건에서 같았습니다.",
        "",
        "에너지가 일치하지 않은 사례와 이유는 `equal_energy.csv`에서 확인할 수 있습니다. "
        "민감도 분석과 각 부하의 기본 파레토 후보는 `cooling_summary.csv`에 기록했습니다.",
        "",
        "## 같은 상대 열화량에서의 비교",
        "",
        f"유효한 고정 RPM을 찾은 비교는 {len(aging_pairs)}/{len(aging_matches)}건입니다. "
        f"그중 가변 냉각의 팬 에너지는 고정 냉각 대비 {less_energy}건에서 작았고 "
        f"{more_energy}건에서 컸으며 {len(aging_pairs) - less_energy - more_energy}건에서 같았습니다. "
        "연속 RPM으로 고정 비교점을 찾았으며 두 실행 모두 가상 온도 상한을 지켰습니다. "
        "상대 열화량의 일치 오차와 비교가 성립하지 않은 사례는 `equal_aging.csv`에 기록했습니다.",
        "",
        "## 해석 범위",
        "",
        "이 결과는 가상 열 모델과 팬 모델의 비교입니다. 실측 부하를 재생한 경우에도 "
        "출력 온도, 팬 에너지, 상대 열화량은 모형이 계산한 값입니다. "
        "실측 온도 추세의 검증에는 별도 수집 세션과 `calibrate` 결과를 사용합니다. "
        "실제 CPU 수명, 실제 팬 전력, 열사이클에 따른 손상은 이번 탐구에서 검증하지 않았습니다.",
    ])
    (out / "analysis.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
