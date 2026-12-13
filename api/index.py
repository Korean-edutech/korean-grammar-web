from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import google.generativeai as genai
import os
import glob
import json
import firebase_admin
from firebase_admin import credentials, firestore

app = FastAPI()

# 1. Gemini API 키 설정
api_key = os.environ.get("GEMINI_API_KEY")
if api_key:
    genai.configure(api_key=api_key)

# 2. Firebase 초기화 (Vercel 환경변수에서 JSON 통째로 읽기)
db = None
if not firebase_admin._apps:
    fb_json = os.environ.get("FIREBASE_CREDENTIALS")
    if fb_json:
        cred_dict = json.loads(fb_json)
        if "private_key" in cred_dict:
            cred_dict["private_key"] = cred_dict["private_key"].replace("\\n", "\n")
        cred = credentials.Certificate(cred_dict)
        firebase_admin.initialize_app(cred)
        db = firestore.client()
else:
    db = firestore.client()

# 프로젝트 루트의 grammar_data 경로 찾기
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GRAMMAR_DIR = os.path.join(BASE_DIR, "grammar_data")


def get_room_list():
    files = glob.glob(os.path.join(GRAMMAR_DIR, "*.txt"))
    return sorted([os.path.basename(f).replace(".txt", "") for f in files])


class ChatRequest(BaseModel):
    room: str
    message: str
    history: list = []  # [{"role": "user"|"model", "text": "..."}]
    lang: str = "한국어"


@app.get("/api/rooms")
@app.get("/rooms")
def list_rooms():
    return {"rooms": get_room_list()}


@app.post("/api/chat")
@app.post("/chat")
def chat(req: ChatRequest):
    if not api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY가 설정되지 않았습니다.")

    file_path = os.path.join(GRAMMAR_DIR, f"{req.room}.txt")
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="문법 교안 파일을 찾을 수 없습니다.")

    with open(file_path, "r", encoding="utf-8") as f:
        target_rules = f.read()

    available_rooms = ", ".join(get_room_list())

    if req.lang == "한국어":
        lang_rule = "모든 답변은 한자나 영어를 섞지 말고 오직 자연스러운 한글(한국어)로만 작성하세요."
    else:
        lang_rule = f"CRITICAL: You MUST answer entirely in {req.lang}."

    system_instruction = f"""
당신은 외국인에게 한국어를 가르치는 친절하고 정밀한 전문 강사입니다.
현재 채팅방 주제: '{req.room}'
개설된 전체 문법 방 목록: [{available_rooms}]

[최우선 규칙 - 타 문법 언급 시 처리 기준]
1. 비교 질문인 경우 (예: '{req.room}'와 다른 문법의 차이점을 물을 때):
   - 아래 [대화 행동 지침]을 그대로 따라 친절하고 자세하게 비교 설명(예문 포함)해 주세요.
   - 설명이 끝난 뒤 해당 다른 문법 방이 목록에 있다면, 답변 맨 마지막에 `[MOVE:목록에_있는_정확한_방이름]` 태그를 붙이세요.
2. 단독 타 문법 질문인 경우 (예: '{req.room}' 언급 없이 오직 다른 문법만 물을 때):
   - 아래 [대화 행동 지침]의 4~11번을 절대 적용하지 마세요.
   - 질문한 문법의 핵심 개념을 1문장으로만 짧게 요약하고({req.lang}로 작성), 목록에 해당 방이 있다면 이동을 안내하며 맨 끝에 반드시 `[MOVE:목록에_있는_정확한_방이름]` 태그를 붙이세요.

[대화 행동 지침 - '{req.room}' 관련 질문일 때만 적용]
0. {lang_rule}
1. 간결성: 답변은 3~4문장 이내로 핵심만 짧게 전달하세요.
2. 출력 언어: 반드시 {req.lang}로 대답하세요.
3. 모든 문법 답변엔 한국어 예문을 정확히 3개씩 덧붙이세요. (질문자가 개수를 지정하면 그만큼 출력)
4. 예문 난이도: 초급 학습자 눈높이에 맞는 쉬운 단문으로 작성하고 글머리 기호(-)를 사용하세요.
5. 변화 과정(예: 가다 + 아요 -> 가요)을 명확히 보여주세요.
6. 마지막에는 현재 문법과 직결된 심화 꼬리 질문 1개를 제안하세요.

[관리자 등록 문법 규칙]
{target_rules}
"""

    try:
        model = genai.GenerativeModel("models/gemini-2.5-flash", system_instruction=system_instruction)
        gemini_history = [{"role": m["role"], "parts": [m["text"]]} for m in req.history]
        chat_session = model.start_chat(history=gemini_history)
        response = chat_session.send_message(req.message)
        return {"reply": response.text}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
