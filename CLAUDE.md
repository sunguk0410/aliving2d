# Aliving2D — Claude Code 안내

## 목표
애니풍 캐릭터 그림 한 장 → **Live2D 장인의 작업 순서를 AI·규칙으로 따라가는** 자동 리깅 → 캡슐(CAPSULE) 앱용 모델. 개인용 로컬 도구, 배포하지 않음.
- 목표 품질은 **Live2D 수작업 쇼케이스 모델**. 가장 중요한 것은 고개 돌릴 때의 자연스러움, 그다음 눈 디테일, 머리카락 흔들림, 표정.
- 사용자와의 대화는 한국어. 비용·시간 제한은 없지만 **GPU는 이 PC(RTX 4060 8GB, RAM 16GB)만** 쓴다. 클라우드 GPU 제안 금지. OpenAI·비전 LLM 같은 GPU 없는 API는 써도 됨.
- 설계 문서: https://claude.ai/artifact/UuXijAnwywxPTXWUYhwsGp (Claude Docs)
- v1(편집기, 공식 기반 엔진, see-through 레이어 그대로 리깅)은 **태그 `v1-final`**에. 2026-11-16 v2로 전환하며 v1 코드는 지움.

## 원칙
- **장인 과정을 따른다**: 파츠 나누기·그려 넣기 → 표정 → 기본 움직임 → 얼굴 각도 XY → 물리. 근거 자료는 설계 문서의 출처(Live2D 공식, 925·乾物ひもの 노트).
- **범용 원칙으로만 규칙을 만든다** (특정 캐릭터의 숫자에 맞추지 말 것. 시험 캐릭터 "채린이"에 특화되면 안 됨): 선은 끊기지 않는 하나의 파츠 / 속눈썹은 가까운 눈꺼풀 선을 따른다(눈 앞머리·눈꼬리 기준) / 눈꺼풀은 자기 속눈썹과 같은 격자로 붙어 움직인다 / 입꼬리는 뾰족하다.
- **보이는 픽셀은 모델 자신의 레이어에서**: AI 그림에서는 그 상태에만 있는 선·모양을 가져오고, 피부 같은 바탕은 모델의 얼굴 레이어를 쓴다(이음새 방지).
- **그림에 없는 상태는 GPT가 같은 얼굴로 그린 그림**(입 벌림, 웃는 눈 ^ ^)에서 가져와 파츠로 쓴다 = Live2D 描き目.
- 고개 돌리기는 **장인 규칙**(그림 한 장 + 원통 머리 모형). 턴어라운드(AI 3/4 그림 섞기)는 비교 후 쓰지 않기로 함(2026-11-16, 중간 각도 겹침). 실험 스크립트는 2026-11-17에 지움(기록은 git `v1-final`·`9783f51`).
- 편집기 파이프라인 단계는 사용자에게 묻지 않고 끝까지 진행, 실패하면 자동으로 대체.

## 구조
| 경로 | 내용 |
|---|---|
| `py/rig.py` | 기준 엔진(Python): 파츠, 변형 격자(`Warp`), 키폼 보간, 불투명도 키폼, 클립·마스크 전용 파츠, PSD 읽기(see-through 옅은 알파 잡티 제거) |
| `py/artisan.py` | 장인 규칙: 좌우 파츠 나누기, 얼굴 기준점, 장인 레이어 순서(see-through 깊이 순서를 믿지 않음), 각도 X·Y 키폼(원통·타원체, 파츠별 깊이 `part_rule`, 폭 `TURN_X` 15°·`TURN_Y` 10°로 제한 - 그림 한 장이라 더 돌리면 옆얼굴·턱이 드러남), `build()`가 아래 단계들을 부름 |
| `py/eye_parts.py` | 눈동자 원 완성, 동공·하이라이트 분리 |
| `py/eyes_rig.py` | 시선 `eyeX/eyeY` (흰자로 클립, 하이라이트는 절반만, 좌우는 눈꼬리 가까이까지 홍채 반지름 0.6~1.0배, 위아래 0.3배) |
| `py/blink_rig.py` | 깜빡임 `eyeOpenL/R`, 웃는 눈 `eyeSmile`: 피부 눈꺼풀(얼굴 레이어 픽셀, 속눈썹과 같은 격자, 흰자보다 3px 큰 마스크로 클립), 속눈썹 위·아래·쌍꺼풀(`split_lashes_corners`, `follow_line`) |
| `py/drawn_eyes.py` | 그린 웃는 눈: GPT ^ ^ 그림의 선만(진한 씨앗에서 키워 통째로, 앞머리 자리는 제외) + 피부: 원본이 보여 주는 곳은 모델 얼굴, 뜬 눈에 가려졌던 곳은 그림의 피부를 모델 색조로 맞춰(차이를 부드럽게 퍼뜨림, 이음새 없음), `eyeSmile` 0.45~0.53에서 나타남(`SMILE_FADE`). 그 아래는 뜬 눈의 눈웃음: 위 눈꺼풀은 거의 그대로(^ ^ 선까지 12%), 아래 눈꺼풀이 반달로 올라옴(45%), 0.45에서 완성(`SMILE_MILD`) — 끝까지 변형하면 눈꼬리가 꺾이고 졸린 눈이 됨 |
| `py/mouth_rig.py` | 입 `mouthOpen`, `mouthForm`: GPT 입 벌린 그림 → 입 마스크 + 입 안(입술까지 통째로 한 파츠, 그림의 피부색·모델보다 밝은 픽셀은 빼고 모델 얼굴이 보이게). 다물 때 입술은 모양 그대로 움직이고 사이의 어두운 입 안(열마다)만 접힘, 렌즈 모양 중간 키폼, 다문 입 폭의 1.15배로 맞춤. 벌린 입이 0.01~0.04에 먼저 깔리고 다문 입이 그 위에서 0.04~0.07에 사라짐 |
| `py/eyewhite_fill.py` | see-through가 흰자 레이어를 안 주면 그려 넣기: 눈동자 중심 위의 가장 가까운 선(위 속눈썹)과 아래 첫 선(아래 속눈썹) 사이 + 눈동자, 색은 원본의 흰 부분을 부드럽게 퍼뜨림 |
| `py/source_paint.py` | 쉬는 상태에서 보이는 픽셀은 원본 그림 색으로 다시 칠함 (see-through 다시 그리기 오류 보정), 가려진 뒷머리는 머리카락 그림자 색(`shade_hidden`), 윤곽선만 있는 속 빈 얼굴 레이어는 피부로 채움(`fill_hollow_face`, 보이는 곳은 원본 색, 눈·입·앞머리 밑과 윤곽선 옆은 주변 피부색) |
| `py/neck_rig.py` | 목(장인 방식): 목은 셔츠 위(원본에서 앞깃이 목 앞에 보이는 곳만 목에서 잘라냄), 턱 위로 숨는 부분은 턱 밑 목 너비 그대로 긴 기둥, 그 숨는 부분은 열마다 바로 아래 원본 턱 그림자 색을 이어 칠함(`shade_neck`, 원본 색 다시 칠하기 뒤). 따로 움직이는 목 그림자 파츠는 어색해서 쓰지 않음 |
| `py/hair_cover.py` | 귀는 머리 옆의 파츠(머리와 같이 움직임), 머리카락이 덮음. **그림 두 장**: GPT '귀 덮은 머리' 그림(머리 크롭에 정렬)을 see-through로 한 번 더 나눠 앞머리는 그쪽 PSD(그 그림 색), 귀·얼굴은 원래 PSD. 그 PSD가 없으면 귀 자리만 GPT 그림으로 덧칠, 그것도 없으면 see-through 머리카락. **귀 덮은 머리는 귀가 머리 다발 사이로 엿보일 때만** 씀(`ear_peek` ≥ `PEEK` 0.08, 귀가 드러나 있거나 이미 가려진 그림은 원본 머리), 작업 옵션 `earCover`(true/false, 없으면 자동, 대시보드 '귀 덮은 머리' 단계에서 선택) |
| `py/hair_rig.py` | 머리카락 흔들림: 레이어는 자르지 않음(사용자 결정, 머리결대로 못 자르면 통째로). 폭을 따라 겹치는 흔들림 구역(합이 1) + 구역마다 두 단 진자 물리 |
| `py/face_expr.py` | 표정: 눈썹 `browLY/RY`·`browLAngle/RAngle`, 눈동자 크기 `eyeBall`, 입 너비 `mouthWide`(모음 `VOWELS` 아·이·우·에·오 = 벌림·모양·너비 조합, model.json `vowels`. 좁힐 때 입꼬리 쪽을 위아래로 벌려 둥글게 `ROUND_CORNERS` 0.5 — 0이면 작은 o가 마름모, 0.9면 큰 O가 네모, 2026-11-25), 효과 파츠(홍조 `cheek`, 눈물 `tear`, 어두운 세로선 `gloom`, 땀 `sweat`, 분노 마크 `anger`, 반짝 `sparkle`, 하트 눈 `heartEyes`, 흰 눈 `blankEyes`), 앞머리 위 반투명 눈썹, 표정 프리셋 27개 `EXPRESSIONS`(옵션 `presets`) → `expressions/*.exp3.json`. **캡슐 표정 8개**(삐짐·행복·경멸·하품·화남·웃음·수줍음·집중 = 백엔드 `live2d_expressions.name` = `label`)는 `expressions.user.json`(모든 모델 공용), 캐릭터별은 `work/<작업>/expressions.json`. 표정은 `params`(얼굴 덮어쓰기) + `add`(고개 자세, 지금 고개 위에 더함, exp3 `Blend: Add`) |
| `py/motions.py` | 모델에는 대기 `idle`·말하기 `talk`만 넣음(`KEEP`, 2026-11-23). 말하기 입은 **O o**(2026-11-25): 입 너비는 '오' 모양(`mouthWide` -0.55)으로 고정, 벌림만 크게·작게(모음 섞지 않음). 리깅 없이 모션만 다시: `python py/motions.py bundles/<작업>`. 정의는 모션 20개(대기·말하기·끄덕·두 번 끄덕·힐끔·갸웃하며 말하기·두리번·반짝 깨기·고개 돌리기·도리도리·인사·시무룩·깜짝·손 흔들기·만세·박수·기지개·생각·수줍음·신남) → `motions/*.motion3.json` (Live2D motion3, 선형 구간). 팔을 머리 위로 올릴 땐 `arc()`로 곧은 팔이 옆을 지나 원을 그림 |
| `py/body_rig.py` | 고개 기울이기 `angleZ`(목 위 축, `body` 옵션 없이도 늘 들어감 `add_head_tilt` - 몸·옷·팔은 가만히), 몸 `bodyX/bodyY/bodyZ`, 숨쉬기 `breath`(옵션 `body`): 허리(하의 맨 위)를 축으로 위치만 보고 키폼, 목 위는 통째로(머리는 몸에 실림) |
| `py/arm_rig.py` | 팔: `handwear`를 좌우 팔로, 중심선 따라 어깨·팔꿈치(43%)·손목(80%), 회전 디포머 가중치(어깨 → 팔꿈치). `armLX/armLY/armRX/armRY` = 손목 위치(팔 길이 단위, `engine/tracking.js`와 같은 값) → 엔진 IK(`solveArm`), 손목 `handL/handR`(손은 아래팔 회전의 35%를 되돌려 늘어짐) |
| `py/cloth_rig.py` | 옷·손 물리: 치마 `swaySkirt`(허리띠 고정, 밑단 흔들림, 몸 Z/X/Y로 진자), 손 늦게 따라오기 `handLag<s>`(엔진이 손목 각도에 더함) |
| `py/outfit.py` | 의상(상의) 교체: 사용자가 넣은 옷 그림 → GPT가 원화의 캐릭터에게 입힘(그림 두 장, 같은 자세) → 원화에 맞춤(머리 쪽 아핀, 차이는 얼굴만 = `head_box` 위 80% `FACE_DOWN`, 옷깃은 옷마다 달라 빼고 잼. `MAX_MISS` 0.10 넘으면 GPT로 다시 그림, `TRIES` 3번 다 넘으면 가장 가까운 그림을 남기고 실패) → see-through → `SWAP`(상의·팔·넥웨어·목) 레이어만 바꿔 끼움. 움직임은 기본 몸과 같은 규칙(위치 기반). 의상마다 숨은 파라미터 `outfit_<id>`(기본 옷 `outfit_default`), 같은 이름 레이어는 섞기 그룹 → 두 의상이 합 1로 교차. 작업 폴더 `outfits.json` + `outfits/<id>/`(cloth·dressed·outfit.png·outfit.psd·state.json). 대시보드 위 막대 '의상': **여러 장 한꺼번에** 골라 이름·code를 미리 넣고 '넣기'(마지막 한 장이 파이프라인을 시작, 돌던 파이프라인은 의상 단계·리깅 뒤에 새로 들어온 의상도 만듦), '다 만들면 바로 캡슐에 올리기'(메이트가 있을 때만) = `outfits.json` `auto` → `serve.py`의 감시(15초마다)가 그 의상이 다 만들어지고 모델에 들어가면 지난 올리기의 폴더로 '캡슐에 올리기'를 그대로 하고 결과는 `autoDone`. **캡슐 의상 code**(Backend_lab ADR 0041·#265, `py/outfit_code.py`): 에피소드가 code(`school_uniform` 등)로 의상을 고르고 프런트는 label = code인 의상을 `setOutfit` → 의상(과 기본 옷 `base`)에 code를 주면 model.json label이 code가 됨(리깅 없이 바로, 앱에는 다음 올리기부터). code 있는 의상은 메이트 의상으로 등록(`PUT /internal/content/mates/{id}/outfits`, 목록 통째로 교체, 모델은 비움 = 같은 모델 안의 의상, 그림은 입힌 그림을 누끼 따서(`outfit.cutout`: see-through 레이어 알파를 모두 합친 실루엣, 가장자리의 흰 배경색 제거, 리깅 때 `outfit_cut.png`·기본 옷 `base_cut.png`) 투명 WebP로 `media/outfit-<code>-<시각>.webp`에 한 번만). code가 하나도 없으면 보내지 않음(다른 등록을 지우지 않게) |
| `py/compose.py` | 계획 B 합치기: 상반신 PSD(몸) + 머리 크롭 PSD(얼굴, 고해상도) → 한 모델 |
| `py/hires.py` | 몸·의상 파츠 텍스처 2배(`tex_scale` 2, 2026-12-02): 좌표·격자·키폼은 1280 캔버스 그대로, 그림만 2배. 파츠가 원래 그림 색을 보여 주는 곳(맨 위 + 색이 그림과 같음 = 그림에서 칠한 곳)은 2배 그림(`base_2x.png`, 의상은 `outfit_2x.png` = 의상 그림 Real-ESRGAN 2배, `pipeline.outfit_2x`)을 그대로, 나머지는 부드럽게 키움. 묶음 `rect`는 캔버스 단위라 엔진은 같은 메시에 더 고운 텍스처(밉맵). 채린 파츠 5.7MB → 14MB |
| `py/pipeline.py` | 명령 하나 파이프라인: 다듬기 → GPT 상반신 원화 → 업스케일 → 몸 see-through → 머리 크롭 → 얼굴 see-through(+입·웃는 눈·귀 덮은 머리 GPT) → 귀 덮은 머리 see-through → 의상(GPT 입히기 + see-through, `outfit.py`) → 리깅. `--from <단계>` |
| `py/render_bundle.py` | 묶음을 Python으로 그려 보기(엔진과 같은 규칙). `--sheet`로 주요 자세 한 장 |
| `studio/index.html` | 대시보드(`/`, 어두운 스튜디오 테마): 왼쪽 작업 레일(+ 새 그림, 아무 데나 끌어 놓기), 위 막대(이름 눌러 바꾸기, 상태, **모델·파츠·그림** 전환, 내보내기), 가운데 무대, 오른쪽 패널(모델: 만드는 동안만 단계·여기부터 다시, 완성 뒤엔 위 막대 '단계'로 / 파츠: 레이어 목록·숨기기 / 그림: 목록). 파츠 무대는 기본이 **모델 파츠**(고친 뒤, 클립 마스크·쉬는 상태 불투명도 반영) 3D 펼치기, '원본 · 얼굴/몸'은 see-through 그대로. 무대의 파츠를 누르면 그 자리에 그려진 파츠가 크게(−/+·휠·끌기·←→), 무대는 휠·−/+ 확대, 끌어 이동. 위 막대 '삭제'(작업·모델 지움, 진행 중이면 멈춘 뒤). 주소 `#작업/모드` |
| `py/export_capsule.py` | 캡슐용 내보내기 zip: `model/`(묶음) + `engine/`(engine.js·player.js·반응표) + `index.html`(재생 페이지) + README. 대시보드 '캡슐용 내보내기' = `GET /api/v2/jobs/<id>/export` |
| `py/export_bundle.py` | 묶음 v2 쓰기 (`model.json` + `parts/*.png`), CLI |
| `py/capsule_upload.py` | **캡슐에 올리기**(대시보드 모델 화면 위 막대): 묶음을 Supabase 버킷 `live2d-model/<이름>/v<번호>/`에 올리고(덮어쓰지 않음), 캡슐 백엔드 관리용 API(Backend_lab ADR 0033 `POST /internal/content/models`)로 등록(**엔진 경로 함께**: `engine/`의 engine.js·player.js·반응표를 공용 폴더 `live2d-model/aliving2d/v<n>/`에 올려 `enginePath`·`playerPath`·`reactionsPath`로 보냄 → 응답의 `engineUrl` 등, 파일이 바뀐 때만 새 버전(`manifest.json` 해시), 이미 등록된 모델은 `python py/capsule_upload.py --runtime <modelId> …`), 메이트: 작업마다 처음 올릴 때 새 메이트를 한 번 만들고(`POST /internal/content/mates`, 작업 폴더 `capsule_target.json`에 기억), 그 뒤 올리기는 그 메이트의 모델만 새 버전으로(`PUT …/mates/{id}/model`). 기존 메이트 고르기는 없음. 메이트가 정해지면 **메이트 이미지**: 모델을 올릴 때 원화 `base_2x.png`로 자동(`auto_images`: 세로 일러스트 = 원화 전체 1200×1800 WebP, 카드 = `head_box.json` 기준 얼굴 중심 3:4 크롭 600×800 WebP, 같은 원화면 다시 안 올림, 직접 올린 그림은 '원화로 다시 만들기'를 누를 때만 바뀜, 실패해도 모델 올리기는 그대로 `imagesError`). 직접 올리기(png/jpg/webp, 10MB까지): `live2d-model/<폴더>/media/<종류>-<시각>.<확장자>`에 새 이름으로 올리고 `PATCH …/mates/{id}/images`(Backend_lab #222)로 등록, 등록 실패면 파일도 지움, 지금 값은 `capsule_target.json`의 `media`. **목소리**(Backend_lab ADR 0036·0045·0046): 공급자 · 목소리 · 모델 · 말투 지시 · 샘플 대사를 골라 '들어 보기'. 공급자는 모델 이름으로 정해짐(`eleven_…` = ElevenLabs, 목소리 = 목소리 ID, 계정 목록에서 고르거나 직접 입력, 말투 지시 없음, 백엔드 ElevenLabsTtsClient와 같은 설정, 키는 `.local/elevenlabs.json` 또는 `ELEVENLABS_API_KEY` / 그 밖은 OpenAI `/v1/audio/speech`, 키는 `seethrough/redraw.py`, tts-1은 말투 지시 없음) → 들어 본 그 샘플만 `media/voice-…mp3`로 올리고 `PUT …/mates/{id}/voice`로 값과 함께 등록(앱 대화 음성이 이 값으로 말함), 지금 값은 `capsule_target.json`의 `voice`. Supabase 키·백엔드 주소·토큰은 `.local/supabase.json`(이 PC만). 올린 기록·SQL은 `work/<작업>/capsule.json`·`capsule/` |
| `py/gpt_image.py` | OpenAI 이미지 편집(키·모델은 `seethrough/redraw.py`) |
| `py/upscale.py` | Real-ESRGAN anime 6B (패키지 없이 직접 정의, 가중치 `.local/models/`) |
| `engine/engine.js` | 브라우저 엔진(WebGL2): 키폼, 불투명도, 섞기 그룹, 클립 마스크, 마스크 전용 파츠, 머리카락 진자 물리(`step`), 팔 회전 디포머 + IK(`model.ARMS`는 tracking.js용) |
| `engine/player.js` | **캡슐용 플레이어**(UI 없음): `CapsuleV2Player.create(canvas, modelJsonUrl, {reactions})` → 혼자 숨쉬기·깜빡임·대기 모션·두리번, `react(trigger, intensity)`, `setExpression`, `playMotion`, `talk(ms)`, `setOutfit(name)`(의상, 0.6초 교차), `track({ParamAngleX…})`(카메라 값, Live2D ID), `trackArms`, `lookAt`. 층 순서는 뷰어와 같음. 시험 페이지 `player/` (`?react=GREETING`) |
| `viewer/index.html` | 뷰어: 표정·모션 버튼, 대기 모션 상시(더하기, `?idle=0`), 아이우에오, 반응 시험, 슬라이더, 마우스 따라 보기, 자동 고개 돌리기, 자동 깜빡임(표정의 눈 뜸에 곱함), 숨쉬기, 손 흔들기, **카메라로 따라 하기**(FaceMesh → `lib/face-features.js`, Hands → `engine/tracking.js` → 팔). 그림 위 확대 −/+·화살표 이동(휠·끌기·키보드도), 시선 따라 보기는 화면에 보이는 눈 위치 기준(확대·이동 반영), 눈은 끝까지·고개는 `?head=`(기본 0.6)만큼, 시간 기준으로 따라감(눈 약 0.05초, 고개 약 0.12초). 주소 옵션 `?expr=`, `?motion=`, `?set=id:값,…`, `?blink=0`, `?breath=0` |
| `bundles/` | 묶음 (캐릭터 그림이라 git 제외) |
| `serve.py` | `npm start` 로컬 서버. `/` → `/studio/`(대시보드), `/api/v2/jobs`. see-through 설치·자동 실행(`seethrough/manager.py`) |
| `seethrough/` | see-through 서버·설치(`server.py`, `manager.py`, `desktop.py`), 그림 다듬기 `prepare.py`, OpenAI 키 `redraw.py`, 변환 후 PSD 정리 `fix_psd.py`(서버가 씀). v1의 표정 그림·공부 자세·Colab, 대회용 Studio·Editor(요청 패널)는 2026-11-17에 지움 |
| `engine/tracking.js` | 카메라 손목 → 팔 값 (v1에서 남김, v2 엔진에 다시 연결할 것) |
| `engine/reactions.default.json` | 캡슐 반응표 v3 = **백엔드 시드 `live2d_reaction_maps`와 같은 행**(표정은 한국어 이름, 플레이어가 label로 찾음). 앱에서는 백엔드가 표정 이름을 직접 보내고, 이 파일은 백엔드 없이 시험할 때(뷰어 '반응 시험', 내보내기 index.html). 백엔드와 맞춰 둘 것 |
| `lib/vendor/` | MediaPipe FaceMesh·Hands 고정 버전 |
| `third_party/see-through` | see-through 원본 (git submodule, Apache-2.0) |

묶음 v2 형식은 `py/export_bundle.py` 맨 위 설명 참고.

## 확인 방법
- 브라우저 없이: `python py/render_bundle.py <묶음> out.png --sheet`
- 실제 엔진: 테스트 서버(`serve.py --port 8765 --no-seethrough --seethrough-port 7999`) + 헤드리스 Chrome `--use-angle=swiftshader --enable-unsafe-swiftshader --screenshot … "…/viewer/index.html?model=…&expr=joy"`

## 규칙
- 실행 산출물·실험 결과는 `.local/v2_runs/`(git 제외, 서빙 안 됨). 서버가 점(.) 폴더는 내주지 않으므로 뷰어용 묶음은 `bundles/`.
- see-through는 `seethrough/.venv`의 Python으로 `third_party/see-through`에서 `inference/scripts/inference_psd_quantized.py --no_group_offload --srcp <그림> --save_dir <폴더> --save_to_psd` (약 20분/장). 얼굴은 해상도가 품질을 정하므로 머리 크롭을 업스케일해서 돌리는 게 좋음(실험 0).
- **GPU 작업은 한 번에 하나**. 사용자의 변환 서버(7860)가 돌고 있으면 기다릴 것(16GB RAM이라 같이 돌면 느려지고 죽음).
- 테스트용 `serve.py`는 `--no-seethrough --seethrough-port <빈 포트>`로.
- 패키지 설치가 막혀 있을 수 있음(자동 모드). 필요한 건 직접 구현하거나 가중치만 받기.
- `sample.psd`, `sample2.psd`는 원작자 그림. **커밋 금지**.
- `LICENSE`의 원작자(hakoniwa) 줄은 지우지 않는다.

## 명령
```bash
npm start                 # http://127.0.0.1:8000/ (v2 뷰어)
npm test                  # Python: 로컬 서버, see-through 서버, desktop.py
python py/export_bundle.py <psd> bundles/<이름> --src <정면 그림> --mouth-open <입 벌린 그림> --smile-eyes <웃는 눈 그림>
python py/gpt_image.py <그림> <출력> --prompt-file <프롬프트> [--size 1024x1024] [--n 2]
```

## 진행 상황 (v2)
- [x] 실험 0: 얼굴 크롭 업스케일 see-through → 해상도는 오르지만 나누는 단위는 그대로
- [x] 실험 1: 눈 파츠 (원 완성, 동공, 하이라이트)
- [x] 실험 2·3: 키폼 엔진(Python·WebGL2), 고개 돌리기 — GPT 목표 그림 맞추기는 실패(GPT가 정면 쪽으로만 돌림) → 장인 규칙으로 결정
- [x] 시선, 깜빡임(피부 눈꺼풀), 속눈썹 위·아래·쌍꺼풀, 그린 웃는 눈, 입(벌림·웃음)
- [x] 명령 하나로 도는 파이프라인 + 대시보드 (두 번째 캐릭터로 일반화 확인: 흰자 없는 경우, 가려진 이마 피부, 귀 자동)
- [x] 머리카락 다발 + 두 단 진자 물리, 몸 X/Y/Z·숨쉬기
- [x] 팔: 어깨·팔꿈치 회전 디포머 + 손목 IK (손은 아래팔에 붙음)
- [x] 표정 27개(파라미터 + 효과 파츠), 모션 12개, 고개 기울이기, 손목, 뷰어 카메라 추적(실제 카메라로는 아직 확인 못 함)
- [x] 깜빡임: 위 속눈썹에 붙은 '쌍꺼풀' 조각은 속눈썹으로(`crease_apart`), 눈꺼풀 피부는 가닥 지운 피부(`clean_skin`); 아·이·우·에·오(입 너비)
- [x] 웃는 눈: 변형 눈꺼풀이 만나는 선을 GPT ^ ^ 그림의 아치 아랫선에 맞춤(`drawn_eyes.fit_smile_line`, 겹선 방지)
- [x] 캡슐 플레이어 `engine/player.js` (반응표 v2, 카메라 값 Live2D ID)
- [x] 의상(상의) 교체: 옷 그림 → GPT 입히기 → see-through → 레이어 바꿔 끼우기, 뷰어 👕 버튼·`player.setOutfit`
- [x] 캡슐에 올리기: 버킷 업로드 + 백엔드 관리용 API 등록 + 메이트에 붙이기 (Backend_lab ADR 0033)
- [ ] 캡슐 프런트에 플레이어 넣기(`format = ALIVING2D_V2`이면 engine.js·player.js), 카메라 추적

## 캡슐 연동 메모
- v2 묶음은 Cubism `.moc3`가 아니라 자체 형식이라, 캡슐 프런트는 `engine/engine.js`(WebGL2)로 그려야 함. `modelJsonUrl`은 묶음의 `model.json`.
- 엔진의 `set/get`이 Live2D 표준 ID(`ParamAngleX/Y/Z`, `ParamEyeLOpen/ROpen`, `ParamMouthOpenY`, `ParamBodyAngleX` …)를 Live2D 단위로 받음(`CapsuleV2.LIVE2D`) → 기존 추적 코드 그대로. 팔은 `model.ARMS` + `tracking.js armParams`.
- 프런트는 `engine.js` + `player.js`만 넣으면 됨: `CapsuleV2Player.create(canvas, modelJsonUrl, {reactions})`, 매 프레임 `track({...})`, 반응이 오면 `react(trigger_type, intensity)`.
- 반응: `live2d_reaction_maps`의 motion · expression 이름 = 묶음의 `motions[].name` · `expressions[].name` (기본표 `engine/reactions.default.json`).
- 모델 등록: 새 모델 기본 형식은 `ALIVING2D_V2`(백엔드 DB 기본값, 2026-11-24). 등록은 SQL·마이그레이션이 아니라 '캡슐에 올리기' → 관리용 API(ADR 0033). 아바타는 Cubism 유지, 말포이는 일단 Cubism.

## 관련 프로젝트
- **캡슐 백엔드**: `C:\Users\kkcc4\IdeaProjects\Backend_lab` (Spring). Live2D 모양의 계약: 모델은 `modelJsonUrl` + `scale`/`offsetX`/`offsetY`, 모션 `{group, file}`, 표정 `{name, file}`. 반응별 표정·모션은 DB(`live2d_reaction_maps`). 프론트는 카메라로 사용자의 얼굴과 손(손목 → 팔)을 매 프레임 따라 한다(`docs/specs/api.md` 18번).
