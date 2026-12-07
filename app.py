import io
import re
import zipfile
from collections import defaultdict
import streamlit as st
from google import genai

# 1. 웹페이지 기본 설정
st.set_page_config(page_title="왓츠앱 시간대별 AI 요약기", page_icon="💬", layout="centered")
st.title("💬 왓츠앱 시간대별 AI 요약기")
st.caption("왓츠앱 '대화 내보내기' 파일(.txt 또는 .zip)을 올리면 시간대별로 깔끔하게 정리해 줍니다.")

# 2. API 키 불러오기 (Secrets 우선, 없으면 직접 입력)
api_key = ""
try:
    api_key = st.secrets.get("GEMINI_API_KEY", "")
except Exception:
    pass

# 3. 왼쪽(또는 상단 메뉴) 사이드바 설정
with st.sidebar:
    st.header("⚙️ 요약 설정")
    if not api_key:
        api_key = st.text_input("Gemini API Key 입력", type="password", help="Google AI Studio에서 발급받은 키를 입력하세요.")

    unit = st.radio(
        "요약 시간 단위",
        ["1시간 단위", "3시간 단위", "6시간 단위 (새벽/오전/오후/밤)"],
        index=1,
    )
    style = st.selectbox(
        "요약 스타일",
        ["핵심 주제 + 할 일(Action Item)", "핵심만 3줄 요약", "대화 흐름 상세 정리"],
    )
    st.markdown("---")
    st.markdown("📱 **파일 내보내기 방법**\n1. 왓츠앱 채팅방 상단 이름 터치\n2. **[대화 내보내기]** → **[미디어 제외]**\n3. 저장된 파일을 여기에 업로드!")

# 4. 파일 읽기 함수 (.zip과 .txt 모두 지원)
def read_uploaded_text(uploaded_file) -> str:
    raw_bytes = uploaded_file.read()
    if uploaded_file.name.lower().endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            txt_files = [
                n for n in zf.namelist()
                if n.lower().endswith(".txt") and not n.startswith("__MACOSX")
            ]
            if not txt_files:
                return ""
            with zf.open(txt_files[0]) as f:
                raw_bytes = f.read()
    return raw_bytes.decode("utf-8", errors="replace")

# 5. 날짜/시간 추출 함수
def extract_date_and_hour(dt_str: str):
    m = re.match(
        r"^(.*?\d{1,4}[./년-]\s*\d{1,2}[./월-]\s*\d{1,4}[.일,]?)\s*(.*)$",
        dt_str.strip(),
    )
    if not m:
        return None
    date_part, time_part = m.group(1), m.group(2)

    time_match = re.search(r"(\d{1,2}):(\d{2})", time_part)
    if not time_match:
        return None

    hour = int(time_match.group(1))
    minute = int(time_match.group(2))

    is_pm = bool(re.search(r"오후|PM", time_part, re.IGNORECASE))
    is_am = bool(re.search(r"오전|AM", time_part, re.IGNORECASE))
    if is_pm and hour < 12:
        hour += 12
    elif is_am and hour == 12:
        hour = 0

    nums = re.findall(r"\d+", date_part)
    if len(nums) == 3 and len(nums[0]) == 4:
        clean_date = f"{nums[0]}-{int(nums[1]):02d}-{int(nums[2]):02d}"
    else:
        clean_date = date_part.strip(" ,.")

    return clean_date, hour, f"{hour:02d}:{minute:02d}"

# 6. 왓츠앱 대화 파싱 함수
IOS_PATTERN = re.compile(r"^\[(.+?)\]\s+([^:]+):\s*(.*)$")
ANDROID_PATTERN = re.compile(
    r"^(\d{1,4}[./년-]\s*\d{1,2}[./월-]\s*\d{1,4}[.일,]?\s*(?:오전|오후|AM|PM|am|pm)?\s*\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM|am|pm)?)\s*-\s*([^:]+):\s*(.*)$"
)

def parse_whatsapp_chat(text: str):
    messages_by_date = defaultdict(list)
    date_order = []
    last_msg = None

    for raw_line in text.splitlines():
        line = (
            raw_line.replace("\u200e", "")
            .replace("\u200f", "")
            .replace("\u202f", " ")
            .replace("\ufeff", "")
            .strip()
        )
        if not line:
            continue

        matched = IOS_PATTERN.match(line) or ANDROID_PATTERN.match(line)
        parsed = extract_date_and_hour(matched.group(1)) if matched else None

        if matched and parsed:
            clean_date, hour, time_str = parsed
            sender = matched.group(2).strip()
            content = matched.group(3).strip()

            if clean_date not in messages_by_date:
                date_order.append(clean_date)

            msg_obj = {
                "hour": hour,
                "time": time_str,
                "sender": sender,
                "text": content,
            }
            messages_by_date[clean_date].append(msg_obj)
            last_msg = msg_obj
        else:
            # 줄바꿈된 이어지는 메시지 처리
            if last_msg is not None and not line.endswith("암호화됩니다."):
                last_msg["text"] += f" {line}"

    return date_order, messages_by_date

def get_slot_info(hour: int, unit_choice: str):
    if unit_choice.startswith("1시간"):
        return hour, f"{hour:02d}:00 ~ {hour+1:02d}:00"
    elif unit_choice.startswith("3시간"):
        start = (hour // 3) * 3
        return start, f"{start:02d}:00 ~ {start+3:02d}:00"
    else:
        if hour < 6:
            return 0, "00:00 ~ 06:00 (새벽)"
        elif hour < 12:
            return 6, "06:00 ~ 12:00 (오전)"
        elif hour < 18:
            return 12, "12:00 ~ 18:00 (오후)"
        else:
            return 18, "18:00 ~ 24:00 (저녁/밤)"

# 7. 메인 화면: 파일 업로드 및 결과 표시
uploaded_file = st.file_uploader("여기에 왓츠앱 대화 파일을 올려주세요 (.txt 또는 .zip)", type=["txt", "zip"])

if uploaded_file:
    raw_text = read_uploaded_text(uploaded_file)
    if not raw_text:
        st.error("파일에서 텍스트를 읽을 수 없습니다. 올바른 왓츠앱 내보내기 파일인지 확인해 주세요.")
        st.stop()

    date_order, messages_by_date = parse_whatsapp_chat(raw_text)

    if not date_order:
        st.warning("대화 형식을 인식하지 못했습니다. 파일 첫 몇 줄을 확인해 주세요.")
        st.code("\n".join(raw_text.splitlines()[:5]))
        st.stop()

    # 날짜 선택 (기본값: 가장 최신 날짜)
    selected_date = st.selectbox(
        "📅 요약할 날짜를 선택하세요",
        options=list(reversed(date_order)),
        index=0,
    )

    day_msgs = messages_by_date[selected_date]

    # 시간대별로 묶기
    slots = defaultdict(list)
    slot_names = {}
    for m in day_msgs:
        s_key, s_label = get_slot_info(m["hour"], unit)
        slots[s_key].append(m)
        slot_names[s_key] = s_label

    sorted_keys = sorted(slots.keys())

    st.info(f"**{selected_date}**에는 총 **{len(day_msgs)}개**의 메시지({len(sorted_keys)}개 시간대)가 있습니다.")

    # 시간대별 대화량 간단 차트
    chart_data = {slot_names[k]: len(slots[k]) for k in sorted_keys}
    st.bar_chart(chart_data)

    # AI 요약 버튼
    if st.button("✨ 선택한 날짜 시간대별 요약하기", type="primary", use_container_width=True):
        if not api_key:
            st.error("사이드바에 Gemini API Key를 먼저 입력해 주세요!")
            st.stop()

        # AI에게 보낼 텍스트 구성
        grouped_text = []
        for k in sorted_keys:
            label = slot_names[k]
            lines = [f"[{m['time']}] {m['sender']}: {m['text']}" for m in slots[k]]
            grouped_text.append(f"=== 시간대: {label} (메시지 {len(lines)}개) ===\n" + "\n".join(lines))

        full_prompt_data = "\n\n".join(grouped_text)

        prompt = f"""당신은 왓츠앱 대화를 시간대별로 정리해 주는 똑똑한 비서입니다.
날짜: {selected_date}
요약 스타일: {style}

아래에는 시간대별로 미리 분류된 대화 내역이 있습니다.
반드시 **각 시간대별로** 아래 형식에 맞춰 한국어로 깔끔하게 요약해 주세요. (대화가 없는 시간대는 쓰지 마세요.)

[출력 형식 예시]
### 🕒 09:00 ~ 12:00
* **핵심 요약:** (주요 대화 주제와 결정 사항)
* **할 일 / 참고:** (내가 답장하거나 챙겨야 할 내용, 없으면 생략)

---
[대화 내역]
{full_prompt_data}
"""

        with st.spinner("Gemini AI가 시간대별로 대화를 읽고 요약 중입니다..."):
            try:
                client = genai.Client(api_key=api_key)
                response = client.models.generate_content(
                    model="gemini-3.8-flash",
                    contents=prompt,
                )
                summary_result = response.text

                st.success("요약이 완료되었습니다!")
                st.markdown(summary_result)

                st.download_button(
                    label="📥 요약 결과 파일로 저장 (.txt)",
                    data=f"[{selected_date} 왓츠앱 시간대별 요약]\n\n{summary_result}",
                    file_name=f"whatsapp_summary_{selected_date}.txt",
                    mime="text/plain",
                )
            except Exception as e:
                st.error(f"요약 중 오류가 발생했습니다: {e}")

    # 원본 대화 확인용 접기/펼치기
    with st.expander("🔍 해당 날짜의 시간대별 원본 대화 보기"):
        for k in sorted_keys:
            st.markdown(f"**{slot_names[k]}**")
            for m in slots[k]:
                st.text(f"[{m['time']}] {m['sender']}: {m['text']}")
