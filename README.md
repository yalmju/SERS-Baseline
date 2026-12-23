# SERS Baseline

라만/SERS 스펙트럼에서 튀는 값(spike)을 지우고 배경(baseline)을 빼 주는 GUI 프로그램이에요.
보정한 스펙트럼의 평균과 표준편차도 같이 저장해요.

| 파일 | 하는 일 |
| --- | --- |
| `app.py` | 프로그램 본체 (PyQt6 창) |
| `SERS_Baseline.spec` | exe 하나로 묶는 PyInstaller 설정 |
| `icon.ico`, `assets/` | 프로그램 아이콘, 화면에 쓰는 그림과 Outfit 글꼴(SIL OFL 라이선스) |
| `README.txt`, `README.pdf` | exe와 같이 나눠 주는 설명서 (이 문서와 같은 내용) |

## 설치

exe만 쓸 때는 `SERS_Baseline.exe`를 더블클릭하면 돼요. 설치는 필요 없어요.
처음 켤 때 창이 뜨기까지 몇 초 걸리는데, 실행할 때마다 내부 파일을 임시 폴더에 푸는 과정이라 정상이에요.

코드로 실행하려면:

```bash
git clone https://github.com/yalmju/SERS-Baseline.git
pip install -r SERS-Baseline/requirements.txt
python SERS-Baseline/app.py
```

exe를 새로 만들려면 `pip install pyinstaller` 후 `pyinstaller SERS_Baseline.spec`을 실행해요. `dist/SERS_Baseline.exe`가 생겨요.

## 사용 순서

1. **Open TXT / CSV…** 로 데이터 파일을 열어요. 여러 개를 한꺼번에 골라도 돼요.
2. 왼쪽 **Baseline parameters**에서 알고리즘과 값을 정해요.
3. 값을 바꾸면 그래프에 바로 반영돼요. 스펙트럼이 300개가 넘는 파일은 **Apply baseline** 을 눌러야 반영돼요.
4. **Save corrected CSV…** 는 보고 있는 파일만, **Save all files…** 는 목록의 모든 파일을 지금 설정으로 보정해서 고른 폴더에 저장해요.

`RAW`는 파일에 있는 원본 그대로, `CORRECTED`는 cosmic ray와 baseline을 뺀 스펙트럼이에요.

**펼쳐보기 메뉴**
- 왼쪽에는 자주 쓰는 것만 보여요. 제목을 누르면 나머지가 펼쳐지고, 다시 누르면 접혀요.
- `Map`: 2D 맵 그림 (매핑 CSV를 열었을 때만 보여요)
- `More settings`: spike thr, spike win, p, max iter, 바로 반영. 기본값과 다르면 제목에 (changed)가 붙어요.
- `View`: 스펙트럼 고르기, baseline 표시, 평균 ± 표준편차
- `Stack`: 여러 파일을 한 그래프에 쌓기

**파일 목록**
- 목록에서 파일을 누르거나, 그래프 오른쪽 위 ◀ ▶ 버튼(Alt+←, Alt+→)으로 옆 파일로 넘겨요. 보정 설정은 모든 파일에 똑같이 적용돼요.
- `Remove`는 목록에서만 빼요. 원본 파일은 지우지 않아요.
- `Update as I change values`를 끄면 Apply baseline을 누를 때만 다시 계산해요.

## 입력 파일

**TXT (스펙트럼 여러 개)**
- 공백이나 탭으로 구분된 숫자 표
- 첫 열 = wavenumber, 나머지 열 = 스펙트럼 하나씩
- 첫 열이 1, 2, 3 … 순번이면 행 번호로 보고 두 번째 열을 wavenumber로 써요

**CSV (라만 2D 매핑)**

```
X num,<nx>
Y num,<ny>
X,Y,<wn1>,<wn2>,...
<x>,<y>,<intensity1>,<intensity2>,...
```

`X num`으로 시작하지 않는 CSV는 TXT와 같은 형식으로 읽어요.

- 첫 줄이 열 이름이면 건너뛰어요.
- 데이터 중간에 빈칸이나 글자가 있으면 위치를 알려 주고 열지 않아요.

## 보정 설정

| 항목 | 기본값 | 뜻 |
| --- | --- | --- |
| Remove cosmic rays (spikes) | 켜짐 | baseline 전에 튀는 값(cosmic ray, 장비 글리치)을 먼저 지움 |
| spike thr | 7.0 | 낮을수록 더 많이 지움. 너무 낮으면 날카로운 실제 피크도 깎여요 |
| spike win | 5 | 비교할 주변 점 개수 (홀수) |
| Algorithm | ALS | ALS 또는 airPLS |
| λ (smoothness) | 1e5 | 클수록 baseline이 매끄러워요 |
| p (asymmetry) | 0.01 | ALS 전용. 작을수록 피크를 덜 깎아요 |
| max iter | 50 | 최대 반복 횟수 |

**spike 제거 방식**
- 각 점을 주변 중앙값과 비교해서, 크게 벗어난 1~2점짜리 뾰족한 값만 주변 중앙값으로 바꿔요.
- 라만 피크는 폭이 넓어서 그대로 남아요.
- 3점 이상 이어진 cosmic ray가 남으면 spike win을 7이나 9로 올려 보세요.

**보기 옵션**
- `Show baseline on RAW`: 원본 그래프에 baseline을 점선으로 표시 (기본은 꺼짐)
- `Show mean ± sd on corrected`: 보정 그래프에 평균선과 ±1 표준편차 음영 표시
- `Spectrum`: 스펙트럼 하나만 보거나 `All overlay`로 전부 겹쳐 보기. 200개가 넘는 매핑은 목록 없이 `All overlay`와 평균으로 봐요. 300개가 넘으면 고르게 뽑은 300개만 선으로 그리고 전체의 최소~최대를 음영으로 보여줘요. 저장과 평균은 항상 전체를 써요.

**STACK 보기**
- `Stack all files`를 켜면 목록의 모든 파일을 한 그래프에 위아래로 쌓아요. 파일마다 보정된 스펙트럼의 평균을 선 하나로 그리고, 목록의 첫 파일이 맨 아래예요.
- `Stack gap`: 파일 사이 간격. 가장 큰 스펙트럼 높이의 몇 %인지로 정해요.
- `Save stack CSV…`: 쌓은 결과를 CSV 하나로 저장해요. STACK 보기를 켜면 왼쪽 아래에 나와요.

**MAP 보기**
- 매핑 CSV를 열고 `Show map`을 켜면 픽셀마다 값 하나를 색으로 칠한 2D 맵이 나와요. 아래에는 고른 픽셀의 보정된 스펙트럼이 나와요.
- `Peak`, `Range`: 맵으로 볼 피크 위치와 범위(cm⁻¹). 처음에는 평균 스펙트럼에서 가장 센 피크로 잡혀요.
- `Value`: `Height`는 범위 안에서 가장 높은 보정값, `Area`는 범위 안의 면적이에요.
- 픽셀을 클릭하면 그 자리의 스펙트럼으로 바뀌어요. 누르기 전에는 값이 가장 큰 픽셀을 보여줘요.
- 색 범위는 맵마다 최솟값~최댓값으로 따로 정해져요. 맵끼리 비교할 때는 색이 아니라 옆 눈금의 숫자를 보세요.

## 저장 파일

- **TXT 입력** → `<이름>_corrected.csv`
  - 열: `wavenumber`, 스펙트럼들, `mean`, `sd` (표본 표준편차, ddof=1)
- **CSV 매핑 입력** → 원본과 같은 `X num / Y num / X,Y,wn` 형식
  - 그대로 2D 맵 프로그램에 다시 넣을 수 있어요
- **Save all files…** 에서 이름이 같은 파일이 있으면 `_corrected_2.csv`처럼 번호를 붙여요
- 그래프 위 저장(디스크) 아이콘 → 지금 보이는 그래프를 PNG(300 dpi), PDF, SVG로 저장해요
- **Map PNG…** → 맵 그림만 저장해요 (300 dpi)
- **Map CSV…** → 픽셀별 `X`, `Y`, 맵 값
- **Save stack CSV…** → `stack_corrected.csv`
  - 열: `wavenumber`, 파일별 평균 (`<이름>`), 간격을 더한 값 (`<이름>_offset`)
  - 세기를 비교하거나 정량할 때는 `_offset`이 없는 열을 써요
  - wavenumber 축이 서로 다른 파일이 섞이면 파일마다 `<이름>_wavenumber` 열이 따로 생겨요

baseline 계산은 [pybaselines](https://pybaselines.readthedocs.io/), 화면은 PyQt6 + matplotlib으로 만들었어요.
