import io
import re
import time
import zipfile
from collections import defaultdict
import streamlit as st
from google import genai

# 1. 웹페이지 기본 설정
st.set_page_config(page_title="왓츠앱 통합 AI 요약기", page_icon="💬", layout="centered")
st.title("💬 왓츠앱 시간대별 AI 요약기")
st.caption("여러 단톡방 파일(.txt 또는 .zip)을 한꺼번에 올려서 날짜·시간대별로 통합 요약할 수 있습니다.")

# 2. API 키 불러오기
api_key = ""
try:
    api_key = st.secrets.get("GEMINI_API_KEY", "")
except Exception:
    pass

# 3. 사이드바 설정
with st.sidebar:
    st.header("⚙️ 요약 설정")
    if not api_key:
        api_key = st.text_input("Gemini API Key 입력", type="password")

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
    st.subheader("🔍 특정 단어/사람만 모아보기")
    keyword_input = st.text_input(
        "필터 키워드 (선택)",
        placeholder="예: dongjin (비우면 전체 요약)",
        help="쉼표(,)로 여러 단어를 넣을 수 있습니다. 예: dongjin, 동진",
    )
    include_context = st.checkbox("키워드 앞뒤 대화 맥락도 포함", value=True)

    st.markdown("---")
    st.markdown("📱 **여러 단톡방 요약 팁**\n각 단톡방에서 [대화 내보내기 → 미디어 제외]로 파일을 저장한 뒤, **여러 파일을 한 번에** 드래그하거나 선택해 올리세요!")

# 4. 파일 읽기 및 방 이름 정리
def clean_room_name(filename: str) -> str:
    name = re.sub(r"\.(zip|txt)$", "", filename, flags=re.IGNORECASE)
    name = re.sub(r"^WhatsApp Chat (with |- )", "", name, flags=re.IGNORECASE)
    name = re.sub(r"(과|와)\s*나눈\s*WhatsApp\s*대화$", "", name)
    return name.strip() or filename

def read_uploaded_text(uploaded_file) -> str:
    uploaded_file.seek(0)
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

# 5. 날짜/시간 추출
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

IOS_PATTERN = re.compile(r"^\[(.+?)\]\s+([^:]+):\s*(.*)$")
ANDROID_PATTERN = re.compile(
    r"^(\d{1,4}[./년-]\s*\d{1,2}[./월-]\s*\d{1,4}[.일,]?\s*(?:오전|오후|AM|PM|am|pm)?\s*\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM|am|pm)?)\s*-\s*([^:]+):\s*(.*)$"
)

def parse_single_chat(text: str, room_name: str):
    msgs = []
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

            msg_obj = {
                "date": clean_date,
                "hour": hour,
                "time": time_str,
                "room": room_name,
                "sender": sender,
                "text": content,
            }
            msgs.append(msg_obj)
            last_msg = msg_obj
        else:
            if last_msg is not None and not line.endswith("암호화됩니다."):
                last_msg["text"] += f" {line}"

    return msgs

def filter_by_keywords(msgs: list, keyword_str: str, with_context: bool) -> list:
    keywords = [k.strip().lower() for k in keyword_str.split(",") if k.strip()]
    if not keywords:
        return msgs

    matched_indices = set()
    for idx, m in enumerate(msgs):
        haystack = f"{m['room']} {m['sender']} {m['text']}".lower()
        if any(k in haystack for k in keywords):
            if with_context:
                for offset in range(-2, 3):
                    ni = idx + offset
                    if 0 <= ni < len(msgs) and msgs[ni]["date"] == m["date"]:
                        matched_indices.add(ni)
            else:
                matched_indices.add(idx)

    return [msgs[i] for i in sorted(matched_indices)]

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

# 6. 메인 화면: 다중 파일 업로드
uploaded_files = st.file_uploader(
    "여기에 왓츠앱 대화 파일들을 올려주세요 (여러 파일 동시 선택 가능 · .txt / .zip)",
    type=["txt", "zip"],
    accept_multiple_files=True,
)

if uploaded_files:
    all_messages = []
    room_counts = {}

    for uf in uploaded_files:
        room_name = clean_room_name(uf.name)
        raw_text = read_uploaded_text(uf)
        if not raw_text:
            continue
        parsed_msgs = parse_single_chat(raw_text, room_name)
        if keyword_input.strip():
            parsed_msgs = filter_by_keywords(parsed_msgs, keyword_input, include_context)

        all_messages.extend(parsed_msgs)
        room_counts[room_name] = len(parsed_msgs)

    if not all_messages:
        st.warning("조건에 맞는 대화를 찾지 못했습니다. 파일 형식이나 필터 키워드를 확인해 주세요.")
        st.stop()

    # 날짜별 정리
    messages_by_date = defaultdict(list)
    for m in all_messages:
        messages_by_date[m["date"]].append(m)

    sorted_dates = sorted(messages_by_date.keys())

    # 업로드된 방 요약 표시
    room_summary_str = ", ".join([f"**{r}**({c}건)" for r, c in room_counts.items()])
    st.caption(f"📂 불러온 채팅방 {len(room_counts)}개: {room_summary_str}")

    # 기간 선택 옵션
    period_options = ["전체 기간 (모든 날짜 한꺼번에)", "최근 7일", "최근 3일"] + list(reversed(sorted_dates))
    selected_period = st.selectbox("📅 요약할 기간(또는 날짜)을 선택하세요", options=period_options, index=0)

    if selected_period == "전체 기간 (모든 날짜 한꺼번에)":
        target_dates = sorted_dates
    elif selected_period == "최근 7일":
        target_dates = sorted_dates[-7:]
    elif selected_period == "최근 3일":
        target_dates = sorted_dates[-3:]
    else:
        target_dates = [selected_period]

    target_msgs = []
    for d in target_dates:
        target_msgs.extend(messages_by_date[d])

    st.info(f"선택한 기간(**{target_dates[0]} ~ {target_dates[-1]}**)에 총 **{len(target_msgs)}개**의 메시지가 있습니다.")

    # 시간대별 대화량 차트 (전체 선택 기간 기준)
    chart_slots = defaultdict(int)
    chart_labels = {}
    for m in target_msgs:
        s_key, s_label = get_slot_info(m["hour"], unit)
        chart_slots[s_key] += 1
        chart_labels[s_key] = s_label
    st.bar_chart({chart_labels[k]: chart_slots[k] for k in sorted(chart_slots.keys())})

    # AI 요약 실행 버튼
    if st.button("✨ 선택한 범위 전체 AI 요약하기", type="primary", use_container_width=True):
        if not api_key:
            st.error("사이드바에 Gemini API Key를 먼저 입력해 주세요!")
            st.stop()

        # 날짜 -> 시간대별로 블록 묶기
        blocks = []
        for d in target_dates:
            day_slots = defaultdict(list)
            slot_names = {}
            for m in messages_by_date[d]:
                s_key, s_label = get_slot_info(m["hour"], unit)
                day_slots[s_key].append(m)
                slot_names[s_key] = s_label

            for s_key in sorted(day_slots.keys()):
                label = slot_names[s_key]
                lines = [f"[{m['room']} | {m['time']}] {m['sender']}: {m['text']}" for m in day_slots[s_key]]
                blocks.append(f"=== 날짜: {d} | 시간대: {label} (메시지 {len(lines)}개) ===\n" + "\n".join(lines))

        # 너무 길 경우 안전하게 약 35,000자 단위로 쪼개서 요약
        MAX_CHARS = 35000
        chunks = []
        current_chunk = []
        current_len = 0
        for b in blocks:
            if current_len + len(b) > MAX_CHARS and current_chunk:
                chunks.append("\n\n".join(current_chunk))
                current_chunk = [b]
                current_len = len(b)
            else:
                current_chunk.append(b)
                current_len += len(b)
        if current_chunk:
            chunks.append("\n\n".join(current_chunk))

        client = genai.Client(api_key=api_key)
        all_summaries = []
        progress_bar = st.progress(0)

        try:
            for idx, chunk_text in enumerate(chunks):
                kw_guide = f"\n참고: 사용자가 특히 '{keyword_input}' 관련 내용에 관심이 있습니다." if keyword_input.strip() else ""
                prompt = f"""당신은 여러 왓츠앱 단톡방의 대화를 날짜와 시간대별로 깔끔하게 통합 정리해 주는 비서입니다.
요약 스타일: {style}{kw_guide}

아래에는 날짜·시간대별로 분류된 여러 채팅방의 대화 내역입니다.
각 줄의 `[채팅방이름 | 시간]`을 참고하여, **날짜 및 시간대별로** 어떤 채팅방에서 무슨 이야기가 오갔는지 한국어로 정리해 주세요.

[출력 형식 예시]
### 📅 2026-12-07 | 🕒 09:00 ~ 12:00
* **[채팅방이름]** 핵심 내용 및 결정 사항
* **할 일 / 참고:** 챙겨야 할 액션 아이템 (없으면 생략)

---
[대화 내역]
{chunk_text}
"""
                response = client.models.generate_content(
                    model="gemini-3.8-flash",
                    contents=prompt,
                )
                all_summaries.append(response.text)
                progress_bar.progress((idx + 1) / len(chunks))
                if idx < len(chunks) - 1:
                    time.sleep(1)

            final_summary = "\n\n---\n\n".join(all_summaries)
            st.success(f"총 {len(chunks)}개 구간 요약이 모두 완료되었습니다!")
            st.markdown(final_summary)

            st.download_button(
                label="📥 전체 요약 결과 파일로 저장 (.txt)",
                data=f"[왓츠앱 통합 요약 ({target_dates[0]} ~ {target_dates[-1]})]\n\n{final_summary}",
                file_name=f"whatsapp_summary_{target_dates[0]}_{target_dates[-1]}.txt",
                mime="text/plain",
            )
        except Exception as e:
            st.error(f"요약 중 오류가 발생했습니다: {e}")

    with st.expander("🔍 불러온 원본 대화 미리보기 (최신 100건)"):
        for m in target_msgs[-100:]:
            st.text(f"[{m['date']} {m['time']} | {m['room']}] {m['sender']}: {m['text']}")
