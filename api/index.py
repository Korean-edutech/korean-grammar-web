from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import google.generativeai as genai
import os
import glob
import json
import uuid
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


class QuizGenerateRequest(BaseModel):
    room: str
    lang: str = "한국어"


class QuizSubmitRequest(BaseModel):
    user_email: str
    room: str
    score: int
    total: int
    details: list


class PostCreateRequest(BaseModel):
    user_email: str
    lang: str
    content: str


class CommentCreateRequest(BaseModel):
    user_email: str
    comment: str


class PostDeleteRequest(BaseModel):
    user_email: str
    admin_password: str = ""


# --- 문법 방 목록 ---
@app.get("/api/rooms")
@app.get("/rooms")
def list_rooms():
    return {"rooms": get_room_list()}


# --- 로그인 / 회원가입 ---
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


# --- 방별 기존 대화 불러오기 & 전체 학습 기록 ---
@app.get("/api/chat-room/{user_email}/{room}")
@app.get("/chat-room/{user_email}/{room}")
def get_room_chat(user_email: str, room: str):
    if not db:
        return {"messages": []}
    doc = db.collection("chats").document(f"{user_email}_{room}").get()
    if doc.exists:
        return {"messages": doc.to_dict().get("messages", [])}
    return {"messages": []}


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


# --- 교안 기반 AI 미니 퀴즈 & 복습 노트 ---
@app.post("/api/quiz/generate")
@app.post("/quiz/generate")
def generate_quiz(req: QuizGenerateRequest):
    if not api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY가 설정되지 않았습니다.")

    file_path = os.path.join(GRAMMAR_DIR, f"{req.room}.txt")
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="문법 교안 파일을 찾을 수 없습니다.")

    with open(file_path, "r", encoding="utf-8") as f:
        target_rules = f.read()

    lang_rule = (
        "문제(q), 보기(options), 해설(explanation)은 모두 자연스러운 한국어로만 작성하세요."
        if req.lang == "한국어"
        else f"문제(q)와 보기(options)는 반드시 자연스러운 한국어(한글)로만 작성하세요. 단, 해설(explanation)은 반드시 {req.lang}로 작성하세요."
    )

    prompt = f"""
당신은 한국어 문법 평가 출제 전문가입니다.
아래 [문법 교안]에 포함된 내용과 규칙만을 근거로 초급 한국어 학습자용 객관식 4지선다 퀴즈를 정확히 3문제 출제하세요.
교안에 없는 문법이나 예외 규칙은 절대 출제하지 마세요.
{lang_rule}

반드시 아래 JSON 형식으로만 응답하세요:
{{
  "quizzes": [
    {{
      "q": "문제 내용",
      "options": ["보기1", "보기2", "보기3", "보기4"],
      "answer": "options 중 정답과 글자 하나 틀리지 않고 똑같은 문자열",
      "explanation": "정답 이유를 1문장으로 간단히 설명"
    }}
  ]
}}

[문법 교안: {req.room}]
{target_rules}
"""

    try:
        model = genai.GenerativeModel(
            "models/gemini-2.5-flash",
            generation_config={"response_mime_type": "application/json"}
        )
        response = model.generate_content(prompt)
        raw_text = response.text.strip()
        if raw_text.startswith("```"):
            raw_text = raw_text.split("```")[1].replace("json", "", 1).strip()
        data = json.loads(raw_text)
        return {"quizzes": data.get("quizzes", [])}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"퀴즈 생성 오류: {str(e)}")


@app.post("/api/quiz/submit")
@app.post("/quiz/submit")
def submit_quiz(req: QuizSubmitRequest):
    if not db:
        return {"ok": True}
    now_str = datetime.now().strftime("%Y/%m/%d %H:%M:%S")
    db.collection("quiz_history").add({
        "user": req.user_email,
        "room": req.room,
        "score": req.score,
        "total": req.total,
        "time": now_str,
        "details": req.details
    })
    chat_doc_id = f"{req.user_email}_{req.room}"
    chat_ref = db.collection("chats").document(chat_doc_id).get()
    messages = chat_ref.to_dict().get("messages", []) if chat_ref.exists else []
    messages.append({
        "role": "assistant",
        "content": f"📝 **[미니 퀴즈 완료]** 방금 이 클리닉에서 {req.total}문제 중 {req.score}문제를 맞혔습니다! 복습이 필요하다면 언제든 질문해 주세요."
    })
    db.collection("chats").document(chat_doc_id).set({"messages": messages})
    return {"ok": True}


@app.get("/api/quiz-history/{user_email}")
@app.get("/quiz-history/{user_email}")
def get_quiz_history(user_email: str):
    if not db:
        return {"records": []}
    docs = db.collection("quiz_history").where("user", "==", user_email).stream()
    records = sorted([d.to_dict() for d in docs], key=lambda x: x.get("time", ""), reverse=True)
    return {"records": records}


# --- 커뮤니티 게시판 ---
@app.get("/api/posts")
@app.get("/posts")
def list_posts():
    if not db:
        return {"posts": []}
    docs = db.collection("posts").order_by("time", direction=firestore.Query.DESCENDING).limit(100).stream()
    return {"posts": [d.to_dict() for d in docs]}


@app.post("/api/posts")
@app.post("/posts")
def create_post(req: PostCreateRequest):
    if not db:
        raise HTTPException(status_code=500, detail="Firebase가 연결되지 않았습니다.")
    post_id = str(uuid.uuid4())
    post_data = {
        "id": post_id,
        "time": datetime.now().strftime("%y/%m/%d %H:%M"),
        "lang": req.lang,
        "content": req.content.strip(),
        "likes": 0,
        "comments": [],
        "user": req.user_email
    }
    db.collection("posts").document(post_id).set(post_data)
    return {"ok": True, "post": post_data}


@app.post("/api/posts/{post_id}/like")
@app.post("/posts/{post_id}/like")
def like_post(post_id: str):
    if not db:
        return {"ok": False}
    ref = db.collection("posts").document(post_id)
    doc = ref.get()
    if doc.exists:
        likes = doc.to_dict().get("likes", 0) + 1
        ref.update({"likes": likes})
        return {"ok": True, "likes": likes}
    raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")


@app.post("/api/posts/{post_id}/comment")
@app.post("/posts/{post_id}/comment")
def comment_post(post_id: str, req: CommentCreateRequest):
    if not db:
        return {"ok": False}
    ref = db.collection("posts").document(post_id)
    doc = ref.get()
    if doc.exists:
        comments = doc.to_dict().get("comments", [])
        comments.append(f"{req.user_email}: {req.comment.strip()}")
        ref.update({"comments": comments})
        return {"ok": True, "comments": comments}
    raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")


@app.post("/api/posts/{post_id}/delete")
@app.post("/posts/{post_id}/delete")
def delete_post(post_id: str, req: PostDeleteRequest):
    if not db:
        return {"ok": False}
    ref = db.collection("posts").document(post_id)
    doc = ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
    is_admin = req.admin_password == ADMIN_PASSWORD
    if is_admin or doc.to_dict().get("user") == req.user_email:
        ref.delete()
        return {"ok": True}
    raise HTTPException(status_code=403, detail="삭제 권한이 없습니다.")


# --- 관리자 로그 ---
@app.post("/api/admin/logs")
@app.post("/admin/logs")
def get_admin_logs(req: AdminRequest):
    if req.password != ADMIN_PASSWORD:
        raise HTTPException(status_code=403, detail="관리자 비밀번호가 틀렸습니다.")
    if not db:
        return {"logs": []}
    logs_ref = db.collection("logs").order_by("time", direction=firestore.Query.DESCENDING).limit(200).stream()
    return {"logs": [doc.to_dict() for doc in logs_ref]}


# --- AI 문법 클리닉 채팅 ---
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
        lang_rule = "모든 답변은 한자(漢字)나 영어를 절대 섞지 말고 오직 자연스러운 한글(한국어)로만 작성하세요. 문법 용어도 무조건 한글로만 적으세요."
    else:
        lang_rule = f"CRITICAL: You MUST answer entirely in {req.lang}. (한국어 문법 용어와 예문은 한글로 표기하고 {req.lang} 번역을 병기하세요.)"

    system_instruction = f"""
당신은 외국인에게 한국어를 가르치는 친절하고 정밀한 전문 강사입니다.
현재 채팅방 주제: '{req.room}'
개설된 전체 문법 방 목록: [{available_rooms}]

[최우선 규칙 - 타 문법 언급 시 처리 기준]
1. 비교 질문인 경우 (예: '{req.room}'와 다른 문법의 차이점을 물을 때):
   - 아래 [대화 행동 지침]을 따라 친절하게 비교 설명(예문 포함)해 주세요.
   - 설명이 끝난 뒤 해당 다른 문법 방이 목록에 있다면, 답변 맨 마지막에 `[MOVE:목록에_있는_정확한_방이름]` 태그를 붙이세요.
2. 단독 타 문법 질문인 경우 (예: '{req.room}' 언급 없이 오직 다른 문법만 물을 때):
   - 아래 [대화 행동 지침]의 예문/말풍선 분리 규칙을 적용하지 마세요.
   - 질문한 문법의 핵심 개념을 1문장으로만 짧게 요약하고({req.lang}로 작성), 목록에 해당 방이 있다면 이동을 안내하며 맨 끝에 반드시 `[MOVE:목록에_있는_정확한_방이름]` 태그를 붙이세요.

[대화 행동 지침 - '{req.room}' 관련 질문일 때만 적용]
0. {lang_rule}
1. 간결성: 핵심 설명은 2~4문장 이내로 짧고 명확하게 전달하세요.
2. 출력 언어: 반드시 {req.lang}로 대답하세요.
3. 예문 정확성: 한국어 예문은 정확히 3개를 제시하세요(사용자가 개수를 지정하면 그만큼). 반드시 현재 설명 중인 특정 규칙(예: ㅂ 불규칙, 축약 등)이 실제로 적용된 동사/형용사만 예문으로 사용하고, 그 핵심 단어에만 `**단어**` 형태로 강조하세요.
4. 강조 표기 규칙: 핵심 문법 형태와 활용형은 `**...**`로 감싸되, `**'어요'**`처럼 따옴표와 별표를 섞지 말고 반드시 `**어요**`처럼 단어만 감싸세요.
5. 변화 과정(예: 아름답다 + 어요 -> **아름다워요**)을 명확히 보여주세요.
6. 말풍선 분리 규칙(매우 중요):
   - [핵심 설명], [예문 1], [예문 2], [예문 3], [마무리 및 꼬리 질문]을 각각 별도의 말풍선으로 나누기 위해 각 블록 사이에 반드시 줄바꿈과 함께 `---SPLIT---`을 단독 줄로 넣으세요.
   - 예시:
     핵심 설명 문장...
     ---SPLIT---
     꽃이 정말 **아름다워요**. (번역)
     ---SPLIT---
     날씨가 쌀쌀해서 조금 **추워요**. (번역)
     ---SPLIT---
     김치가 너무 **매워요**. (번역)
     ---SPLIT---
     마지막 꼬리 질문 1개

[관리자 등록 문법 규칙]
{target_rules}
"""

    try:
        model = genai.GenerativeModel("models/gemini-2.5-flash", system_instruction=system_instruction)
        gemini_history = [
            {"role": "model" if m["role"] in ("model", "assistant") else "user", "parts": [m["text"]]}
            for m in req.history if m.get("text")
        ]
        chat_session = model.start_chat(history=gemini_history)
        response = chat_session.send_message(req.message)
        reply_text = response.text

        if db and req.user_email:
            db.collection("logs").add({
                "time": datetime.now().strftime("%Y/%m/%d %H:%M:%S"),
                "user": req.user_email,
                "lang": req.lang,
                "room": f"{req.room} 클리닉",
                "prompt": req.message
            })
            chat_doc_id = f"{req.user_email}_{req.room}"
            updated_msgs = [
                {"role": "assistant" if m["role"] == "model" else m["role"], "content": m["text"]}
                for m in req.history
            ]
            updated_msgs.append({"role": "user", "content": req.message})
            updated_msgs.append({"role": "assistant", "content": reply_text})
            db.collection("chats").document(chat_doc_id).set({"messages": updated_msgs})

        return {"reply": reply_text}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
