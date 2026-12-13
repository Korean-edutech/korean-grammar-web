from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import google.generativeai as genai
import os
import glob
import json
from datetime import datetime
import firebase_admin
from firebase_admin import credentials, firestore

app = FastAPI()

# 1. Gemini API 키 설정
api_key = os.environ.get("GEMINI_API_KEY")
if api_key:
    genai.configure(api_key=api_key)

# 2. Firebase 초기화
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

ADMIN_PASSWORD = "chamut"
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GRAMMAR_DIR = os.path.join(BASE_DIR, "grammar_data")


def get_room_list():
    files = glob.glob(os.path.join(GRAMMAR_DIR, "*.txt"))
    return sorted([os.path.basename(f).replace(".txt", "") for f in files])


class AuthRequest(BaseModel):
    email: str
    password: str


class ChatRequest(BaseModel):
    user_email: str
    room: str
    message: str
    history: list = []
    lang: str = "한국어"


class AdminRequest(BaseModel):
    password: str


@app.get("/api/rooms")
@app.get("/rooms")
def list_rooms():
    return {"rooms": get_room_list()}


@app.post("/api/login")
@app.post("/login")
def login(req: AuthRequest):
    if not db:
        raise HTTPException(status_code=500, detail="Firebase가 연결되지 않았습니다.")
    user_ref = db.collection("users").document(req.email).get()
    if user_ref.exists and user_ref.to_dict().get("password") == req.password:
        return {"ok": True, "email": req.email}
    raise HTTPException(status_code=401, detail="이메일 또는 비밀번호가 일치하지 않습니다.")


@app.post("/api/signup")
@app.post("/signup")
def signup(req: AuthRequest):
    if not db:
        raise HTTPException(status_code=500, detail="Firebase가 연결되지 않았습니다.")
    user_ref = db.collection("users").document(req.email).get()
    if user_ref.exists:
        raise HTTPException(status_code=400, detail="이미 가입된 이메일입니다.")
    db.collection("users").document(req.email).set({
        "email": req.email,
        "password": req.password,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    })
    return {"ok": True, "email": req.email}


@app.get("/api/history/{user_email}")
@app.get("/history/{user_email}")
def get_history(user_email: str):
    if not db:
        return {"chats": []}
    chats_ref = db.collection("chats").stream()
    my_chats = []
    prefix = f"{user_email}_"
    for doc in chats_ref:
        if doc.id.startswith(prefix):
            room_name = doc.id[len(prefix):]
            my_chats.append({"room": room_name, "messages": doc.to_dict().get("messages", [])})
    return {"chats": my_chats}


@app.post("/api/admin/logs")
@app.post("/admin/logs")
def get_admin_logs(req: AdminRequest):
    if req.password != ADMIN_PASSWORD:
        raise HTTPException(status_code=403, detail="관리자 비밀번호가 틀렸습니다.")
    if not db:
        return {"logs": []}
    logs_ref = db.collection("logs").order_by("time", direction=firestore.Query.DESCENDING).limit(200).stream()
    return {"logs": [doc.to_dict() for doc in logs_ref]}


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
   - 아래 [대화 행동 지침]의 3~6번을 절대 적용하지 마세요.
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
        gemini_history = [{"role": "model" if m["role"] in ("model", "assistant") else "user", "parts": [m["text"]]} for m in req.history]
        chat_session = model.start_chat(history=gemini_history)
        response = chat_session.send_message(req.message)
        reply_text = response.text

        # Firestore에 질문 로그 및 대화 기록 저장
        if db and req.user_email:
            db.collection("logs").add({
                "time": datetime.now().strftime("%Y/%m/%d %H:%M:%S"),
                "user": req.user_email,
                "lang": req.lang,
                "room": f"{req.room} 클리닉",
                "prompt": req.message
            })
            chat_doc_id = f"{req.user_email}_{req.room}"
            updated_msgs = [{"role": "assistant" if m["role"] == "model" else m["role"], "content": m["text"]} for m in req.history]
            updated_msgs.append({"role": "user", "content": req.message})
            updated_msgs.append({"role": "assistant", "content": reply_text})
            db.collection("chats").document(chat_doc_id).set({"messages": updated_msgs})

        return {"reply": reply_text}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
