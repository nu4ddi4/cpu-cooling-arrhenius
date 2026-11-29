# CPU 온도 이력과 아레니우스 상대 열화량

> **상태 안내 (실험 완료 / 아카이브 예정)**  
> CPU 쿨링 실험이 완료되어 더 이상 사용하지 않으며, 아카이브(보관) 예정입니다. (2026-11-30)

고등학교 물질과 에너지 탐구 프로젝트입니다. 평균 온도가 같은 세 온도 이력에서 상대 열화량을 계산하고, 가상 CPU에서 세 냉각 방식의 팬 에너지와 상대 열화량을 비교합니다. Ubuntu 실측 온도 검증은 별도로 수행합니다.

[실험 결과, 그래프, 비교표](docs/experiment-results/README.md)

## 설치와 실행

Ubuntu에서 Python 3.11 이상을 사용합니다. 저장소 디렉터리 안에서 다음 명령을 실행합니다. 그래프를 그릴 때만 Matplotlib가 필요합니다.
Ubuntu에서 `venv`를 사용할 수 없으면 시스템의 `python3-venv` 패키지가 필요합니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[plots]'
```

아래 실험 명령과 기능 테스트는 실행 승인을 받은 뒤 사용합니다. 실행마다 새 출력 디렉터리를 지정합니다.

### 1. 온도 이력만 사용한 화학 실험

```bash
cpu-cooling simulate --chemistry-only --out results/chemistry
cpu-cooling plot --from results/chemistry
```

온도 이력은 60 °C에서 60분, 50 °C와 70 °C에서 차례로 30분씩, 50 °C와 70 °C를 5분씩 6회 교대로 구성됩니다. 셋의 평균 온도는 60 °C입니다. 각 구간에서 아레니우스 가속 계수에 체류 시간을 곱해 더합니다. 활성화 에너지 0.7 eV에서 식으로 계산한 기준 열화량은 일정 조건에서 60분이고 두 변동 조건은 각각 약 75분입니다. 두 변동 조건을 비교하면 이 가산 모델이 온도별 체류 시간만 반영하며 열사이클 횟수의 효과는 포함하지 않는다는 점을 확인할 수 있습니다.

### 2. 가상 CPU의 냉각 방식 비교

```bash
cpu-cooling simulate --config configs/default.toml --out results/virtual
cpu-cooling plot --from results/virtual
cpu-cooling simulate --config configs/default.toml --integration-s 0.5 --out results/virtual-half-step
```

기본 비교는 고정 RPM 5개, 온도 구간 제어, 예측 시간 10·30·60·120초입니다. 각 제어는 1초마다 현재 부하를 받고 미래에는 그 부하가 이어진다고 가정합니다. 적분 간격 변경은 제어 갱신 주기를 유지한 채 열화 적분의 정밀도만 바꿉니다. 예측 제어의 비용 근사가 달라지면 RPM 선택도 달라질 수 있으므로 두 결과를 비교할 때 에너지와 열화량을 함께 봅니다.

- `analysis.md`는 화학 실험과 시나리오별 결과 요약입니다.
- `chemistry_summary.csv`와 `chemistry_intervals.csv`에는 온도 이력과 등가 초가 들어갑니다.
- `cooling_summary.csv`에는 공통 비용, 온도 지표, 팬 에너지, 열화량, 상한 개입 횟수와 시나리오별 기본 조건의 파레토 후보가 들어갑니다. 상한 보호가 개입한 고정 RPM 실행은 설정 RPM과 개입 횟수를 함께 읽습니다. `cooling_timeseries.csv`에는 기본 비교 실행의 부하, 온도, 요청·적용 RPM, 누적값이 들어갑니다.
- `equal_energy.csv`의 `matched` 행은 같은 가상 팬 에너지에서의 비교입니다. 두 실행 모두 온도 상한을 지키고 고정 RPM이 유지됐으며 에너지가 허용 오차 1% 이내인 경우에만 열화량 차이를 계산합니다. 차이가 음수면 해당 가변 방식의 상대 열화량이 더 작습니다.
- `equal_aging.csv`는 기본 냉각 비교에서 상대 열화량이 1% 이내로 같은 연속 고정 RPM을 찾은 결과입니다. 두 실행 모두 가상 온도 상한을 준수하고 고정 RPM에 상한 보호가 개입하지 않아야 합니다. 팬 에너지 차이가 음수면 가변 냉각의 에너지 추정치가 더 낮습니다.
- `config.toml`은 입력 설정 사본이고 `run.json`에는 실행에 실제 사용된 설정, 입력 출처와 해시가 포함됩니다. `figures/`에는 화면 없이 생성할 수 있는 PNG가 저장됩니다. Ubuntu 기본 설치에서도 글꼴에 의존하지 않도록 그래프 축과 범례에는 영문을 사용했습니다.

승인된 서버 로그를 추가하려면 CPU 사용률의 단위를 0~100%로 맞추고 `elapsed_s,cpu_percent` 열로 내보냅니다. 각 사용률 값은 그 시각에서 끝나는 관측 구간의 평균으로 해석합니다.

```bash
cpu-cooling simulate --out results/server-replay \
  --replay data/observed/server.csv --replay-source observed_server --replay-interval-s 1
```

이 PC 로그에는 `observed_local`을 지정합니다. 시뮬레이터는 첫 연속 15분을 사용하며, 결측이나 예상 간격 두 배를 넘는 공백을 가로지르지 않습니다. 로그가 짧으면 더 긴 세션을 수집하거나 실험 설정의 지속 시간을 명시적으로 줄입니다. 가상 비교에서는 실측 로그의 **부하만** 사용하며 출력 온도와 팬 에너지는 모형이 계산합니다.

### 3. 실측 CPU 온도 검증

세 세션에서 유휴 구간, 평소 사용하던 작업, 작업 종료 이후 냉각 구간을 기록합니다. 여러 세션을 겹쳐 실행하지 않습니다. 별도 온도계가 있으면 시작과 끝의 온도를 실험 노트에 기록하고, 시작값을 CSV에도 남기고 싶으면 `--ambient-c`를 설정합니다.

```bash
cpu-cooling collect --out data/observed/train-1.csv --interval-s 1 --duration-s 900
cpu-cooling collect --out data/observed/train-2.csv --interval-s 1 --duration-s 900
cpu-cooling collect --out data/observed/holdout.csv --interval-s 1 --duration-s 900

cpu-cooling calibrate --train data/observed/train-1.csv data/observed/train-2.csv \
  --holdout data/observed/holdout.csv --expected-interval-s 1 --out results/observed-validation
cpu-cooling plot --from results/observed-validation
```

CSV의 CPU 사용률과 패키지 전력은 연속 관측값의 차이로 계산합니다. 패키지 카운터를 읽을 수 없거나 카운터 순환과 리셋을 구분하기 어려운 경우에는 빈칸을 남깁니다. JSON에 센서 이름, 설정, 관측 출처를 기록합니다. `Tctl`은 센서 그대로의 온도 지표로 기록합니다. 팬 센서가 여러 개면 CPU로 표시된 채널을 우선하며, 어떤 채널을 썼는지는 JSON에서 확인할 수 있습니다. 수집 중 하드웨어 제어 파일에는 쓰지 않습니다.

보정은 관측된 부하를 입력으로 사용해 유휴 평형 온도, 사용률에 따른 온도 상승 폭, 시간상수 세 개를 추정합니다. 별도 검증 세션에서는 연속 구간의 첫 온도로 초기화하고, 이후 온도를 재입력하지 않고 예측합니다. `temperature_validation.json`에는 오차와 초기 온도를 유지하는 기준선의 오차가 들어갑니다. 시간상수가 탐색 경계에 있거나 부하 변화가 작으면 파라미터 해석에 주의합니다. 이 검증 범위는 관측한 장비의 온도 추세입니다.

### 4. 짧은 실측을 추가하고 적응형 보정 비교

기존 기록에 8분도 추가할 수 있습니다. 유휴 2분, 평소 작업 4분, 작업 종료 후 2분을 각각 기록하고 작업 시작과 종료 경과 시간을 적습니다. 아래의 120과 360은 실제 작업 경계를 기록한 값으로 바꿀 수 있습니다.

```bash
cpu-cooling collect --out data/observed/followup.csv --interval-s 1 --duration-s 480
cpu-cooling calibrate-adaptive --train data/observed/train-1.csv data/observed/train-2.csv \
  --evaluate data/observed/holdout.csv data/observed/followup.csv \
  --last-work-range-s 120 360 --out results/adaptive
cpu-cooling plot --from results/adaptive
cpu-cooling forecast --from results/adaptive --seconds 60 --out results/live-forecast
```

- 초기 두 기록으로 동일한 계수를 구합니다. 기본 60초 구간에서는 첫 온도로 시작한 뒤 예측을 작성하고, 실측과 채점한 뒤, 누적 및 적응형 모델을 다시 맞춥니다. `observed_load`는 관측 구간 부하를 순서대로 입력하고, `persisted_load`는 시작 시점에 확보한 부하를 그대로 유지하는 예측입니다. 첫 부하가 결측이면 유지 예측에 0% 가정을 씁니다. `forecast`는 최신 보정 계수와 약 1초 동안 읽은 현재 CPU 사용률·온도를 이용해 예상 온도와 상대 열화량을 저장합니다.
- `configs/adaptive.toml`에서 주기, 데이터 범위, 가중치, 충분한 학습에 필요한 기록량, 모델 계수와 센서 범위를 정합니다. 적응형 보정에서는 기록상 5분 이전 데이터의 기본 가중치가 절반입니다. PC가 기록을 하지 않은 시간은 이 가중치에서 제외합니다.
- `adaptive_predictions.csv`는 구간별 입력과 예측, `adaptive_blocks.csv`는 갱신 직전 계수와의 비교, `adaptive_updates.csv`는 계수·학습 범위·연산 시간, `adaptive_summary.csv`는 전체·세션·온도 범위별 오차를 담습니다. 작업 경계를 지정했다면 마지막 세션의 유휴, 작업 및 냉각 전환 구간별 오차도 기록합니다. `adaptive_sessions.csv`에서 데이터 출처, 결측, 센서 오류와 공백 수를 확인할 수 있습니다. 현재 작업의 부하를 반영하려면 종료된 새 세션을 뒤에 추가하고 다른 출력 폴더로 다시 실행합니다.
- 관측 온도와 예상 온도를 동일한 아레니우스 식에 대입한 상대 열화량의 차이를 비교합니다. 누적 오차는 과대·과소 추정이 상쇄될 수 있으므로 절대 구간 오차도 함께 확인합니다. 실제 CPU의 장기 손상이나 팬 성능은 이 데이터에서 검증할 수 없습니다.

## 모델 해석과 출처

- 아레니우스 식에 넣는 온도는 켈빈이며, 열화량 단위는 **기준 온도에서의 등가 초**입니다. 0.7 eV는 제조사의 HTOL 적용 사례에 근거한 비교 기준입니다. CPU 수명과 고장 확률을 알아내려면 고장 메커니즘과 실제 장기 시험 자료가 별도로 필요합니다. [IUPAC 아레니우스 식](https://goldbook.iupac.org/terms/view/A00446) · [NIST 가속 모델](https://www.itl.nist.gov/div898/handbook/apr/section1/apr151.htm) · [Analog Devices HTOL](https://www.analog.com/en/support/quality-and-reliability/reliability/wafer-fabrication-data/details-of-reliability-calculations.html)
- 단일 열저항·열용량 모델은 칩 내부의 온도 분포를 생략합니다. 팬의 전력과 RPM 간 세제곱 관계도 근사이므로 표의 팬 에너지는 가상 CPU의 추정값입니다. 실제 CPU의 냉각 성능과 냉각기 전력에 대한 검증 범위는 포함하지 않습니다. [HotSpot 논문](https://www.cs.virginia.edu/~skadron/Papers/thermal_taco04.pdf) · [미국 에너지부 팬 상사 법칙 사례](https://bbsc.energy.gov/sites/default/files/2016-Innovative-Industrial-Approaches-Successful-Approaches-to-Reducing-Electricity-Consumption-Industrial-TUES.pdf)
- 커널이 제공하는 채널은 장비마다 다릅니다. 센서 값을 기록하는 방법과 단위는 커널 문서를 기준으로 구현했습니다. [procfs](https://docs.kernel.org/filesystems/proc.html) · [hwmon](https://docs.kernel.org/hwmon/sysfs-interface.html) · [k10temp](https://docs.kernel.org/hwmon/k10temp.html) · [powercap](https://docs.kernel.org/power/powercap/powercap.html)
- 가중합은 각 후보의 상대 열화량과 팬 에너지를 비교하는 기준입니다. 파레토 후보는 이번 실험에서 관측한 결과 집합의 범위에서 해석합니다. [Stanford 다목적 최적화 강의](https://see.stanford.edu/Course/EE364A/89)

## 검증과 파일 구조

승인 후 `python -m unittest discover -s tests -v`로 공식, 온도 이력, 센서 결측, 가상 온도 상한, 에너지 매칭과 모형 보정을 검증합니다. `src/cpu_cooling/`에 기능별 모듈, `configs/`에 설정, `data/`의 `observed/`와 `synthetic/`에 입력 자료, `results/`에 결과를 둡니다. 기본 합성 부하는 실행할 때 결정적으로 생성합니다. 원본 실측 로그와 실행 결과는 Git 추적에서 제외합니다.
