# -*- coding: utf-8 -*-
"""
효도온 AI - 재가복지센터 운영 에이전트 시제품
실행: pip install -r requirements.txt
     streamlit run app.py

주의: 교육/시연용 프로토타입입니다. 실제 수급자 개인정보를 입력하지 마세요.
      장기요양 급여·의료 판단·응급판단·법정 청구를 자동 결정하지 않습니다.
"""
from __future__ import annotations

import os
import json
import sqlite3
from datetime import datetime, date, time, timedelta
from typing import Optional

import pandas as pd
import streamlit as st

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "hyodoon_ai_demo.db")

st.set_page_config(page_title="효도온 AI", page_icon="🏡", layout="wide")

# -----------------------------
# Database
# -----------------------------
def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_conn() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS clients(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL, area TEXT, preferred_days TEXT,
            preferred_time TEXT, notes TEXT, active INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS caregivers(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL, area TEXT, available_days TEXT,
            start_time TEXT, end_time TEXT, skills TEXT,
            active INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS visits(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL, caregiver_id INTEGER,
            visit_date TEXT NOT NULL, start_time TEXT NOT NULL,
            end_time TEXT NOT NULL, status TEXT DEFAULT '검토대기',
            request_note TEXT, created_at TEXT,
            FOREIGN KEY(client_id) REFERENCES clients(id),
            FOREIGN KEY(caregiver_id) REFERENCES caregivers(id)
        );
        CREATE TABLE IF NOT EXISTS care_notes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL, caregiver_id INTEGER,
            visit_date TEXT NOT NULL, raw_note TEXT NOT NULL,
            summary TEXT, reviewed INTEGER DEFAULT 0,
            created_at TEXT,
            FOREIGN KEY(client_id) REFERENCES clients(id),
            FOREIGN KEY(caregiver_id) REFERENCES caregivers(id)
        );
        CREATE TABLE IF NOT EXISTS inquiries(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_label TEXT, channel TEXT, inquiry TEXT,
            summary TEXT, status TEXT DEFAULT '신규',
            created_at TEXT
        );
        """)
    seed_demo_data()

def seed_demo_data():
    with get_conn() as con:
        n = con.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        if n == 0:
            clients = [
                ("가상 어르신 A","오산시 대원동","월,수,금","09:00-11:00","낙상 예방에 유의"),
                ("가상 어르신 B","오산시 세마동","화,목","10:00-12:00","방문 전 보호자 연락"),
                ("가상 어르신 C","오산시 중앙동","월,화,목","13:00-15:00","익숙한 담당자 선호"),
                ("가상 어르신 D","화성시 병점권","수,금","14:00-16:00","가상 데이터"),
                ("가상 어르신 E","오산시 남촌동","월,수","15:00-17:00","가상 데이터"),
            ]
            con.executemany("INSERT INTO clients(name,area,preferred_days,preferred_time,notes) VALUES(?,?,?,?,?)", clients)
        n = con.execute("SELECT COUNT(*) FROM caregivers").fetchone()[0]
        if n == 0:
            staff = [
                ("요양보호사 가","오산시 대원동","월,수,금","08:00","17:00","일상생활지원"),
                ("요양보호사 나","오산시 세마동","화,목","09:00","17:00","신체활동지원"),
                ("요양보호사 다","오산시 중앙동","월,화,수,목,금","09:00","18:00","일상생활지원,인지활동"),
            ]
            con.executemany("INSERT INTO caregivers(name,area,available_days,start_time,end_time,skills) VALUES(?,?,?,?,?,?)", staff)

init_db()

def qdf(sql, params=()):
    with get_conn() as con:
        return pd.read_sql_query(sql, con, params=params)

def execute(sql, params=()):
    with get_conn() as con:
        cur = con.execute(sql, params)
        con.commit()
        return cur.lastrowid

def day_kor(d: date) -> str:
    return ["월","화","수","목","금","토","일"][d.weekday()]

def hhmm_to_minutes(s: str) -> int:
    h, m = map(int, s.split(":"))
    return h*60+m

def overlaps(a_start, a_end, b_start, b_end):
    return max(hhmm_to_minutes(a_start), hhmm_to_minutes(b_start)) < min(
        hhmm_to_minutes(a_end), hhmm_to_minutes(b_end))

def caregiver_conflicts(caregiver_id, visit_date, start, end, exclude_id=None):
    sql = """SELECT * FROM visits WHERE caregiver_id=? AND visit_date=?
             AND status IN ('확정','검토대기')"""
    params = [caregiver_id, visit_date]
    rows = qdf(sql, params)
    for _, row in rows.iterrows():
        if exclude_id and int(row["id"]) == int(exclude_id):
            continue
        if overlaps(start, end, row["start_time"], row["end_time"]):
            return True
    return False

def recommend_caregivers(client_id, visit_date, start, end):
    client = qdf("SELECT * FROM clients WHERE id=?", (client_id,))
    if client.empty:
        return []
    c = client.iloc[0]
    day = day_kor(date.fromisoformat(visit_date))
    staff = qdf("SELECT * FROM caregivers WHERE active=1")
    scored = []
    for _, p in staff.iterrows():
        reasons = []
        available_days = [x.strip() for x in str(p["available_days"]).split(",")]
        if day not in available_days:
            continue
        if hhmm_to_minutes(start) < hhmm_to_minutes(p["start_time"]) or hhmm_to_minutes(end) > hhmm_to_minutes(p["end_time"]):
            continue
        if caregiver_conflicts(int(p["id"]), visit_date, start, end):
            continue
        score = 0
        if str(p["area"]).split()[-1] == str(c["area"]).split()[-1]:
            score += 2
            reasons.append("생활권 근접")
        if day in str(c["preferred_days"]).split(","):
            score += 1
            reasons.append("희망요일 일치")
        scored.append({"요양보호사":p["name"], "ID":int(p["id"]), "적합도(참고)":score,
                       "추천 사유":", ".join(reasons) or "근무 가능조건 충족"})
    return sorted(scored, key=lambda x:x["적합도(참고)"], reverse=True)

# -----------------------------
# Optional LLM helper
# -----------------------------
def llm_text(task: str, source: str) -> tuple[str, str]:
    """OpenAI API key가 있으면 요약 초안을 생성. 없으면 안전한 규칙 기반 초안 반환."""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if api_key:
        try:
            from openai import OpenAI
            client = OpenAI(api_key=api_key)
            resp = client.responses.create(
                model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
                instructions=(
                    "당신은 재가복지센터의 행정 보조 도구입니다. 제공된 텍스트만 요약하세요. "
                    "없는 사실을 만들지 말고 의료진단, 투약지시, 응급판단을 하지 마세요. "
                    "개인정보가 포함되면 최소한으로 반복하고, 불확실한 내용은 확인 필요라고 표시하세요."
                ),
                input=f"업무: {task}\n원문:\n{source}"
            )
            return resp.output_text, "AI 초안 — 담당자 검토 필요"
        except Exception as e:
            return f"AI 연결에 실패했습니다. 규칙 기반 초안을 사용하세요. 오류 유형: {type(e).__name__}", "AI 연결 오류"
    # API 없이도 실행 가능한 기본 요약
    clean = " ".join(source.split())
    if task == "방문기록 요약":
        return ("[방문기록 초안]\n" + clean[:700] +
                "\n\n확인 필요: 방문일시, 실제 제공 서비스, 관찰 사실, 특이사항, 후속 조치 여부를 작성자가 확인하세요.",
                "규칙 기반 초안 — 담당자 검토 필요")
    return ("[상담 요약 초안]\n" + clean[:700] +
            "\n\n후속 확인: 문의자의 동의 여부, 장기요양 인정 여부, 상담 예약 필요 여부를 담당자가 확인하세요.",
            "규칙 기반 초안 — 담당자 검토 필요")

# -----------------------------
# UI
# -----------------------------
st.title("🏡 효도온 AI | 재가복지센터 통합 운영 에이전트")
st.caption("시제품 · 가상 데이터 전용 · AI는 행정을 보조하며 최종 판단은 담당자가 합니다.")

with st.sidebar:
    st.header("운영 메뉴")
    menu = st.radio("기능 선택", [
        "대시보드", "어르신 관리", "요양보호사 관리",
        "방문 일정·배정 에이전트", "방문기록 에이전트",
        "상담관리 에이전트", "운영 리포트", "설정·주의사항"
    ])
    st.divider()
    st.caption("데이터 저장 위치")
    st.code(DB_PATH, language="text")

if menu == "대시보드":
    clients = qdf("SELECT * FROM clients WHERE active=1")
    staff = qdf("SELECT * FROM caregivers WHERE active=1")
    visits = qdf("SELECT * FROM visits")
    notes = qdf("SELECT * FROM care_notes")
    today = date.today().isoformat()
    today_visits = visits[visits["visit_date"] == today] if not visits.empty else visits
    c1,c2,c3,c4 = st.columns(4)
    c1.metric("등록 어르신", len(clients))
    c2.metric("활동 요양보호사", len(staff))
    c3.metric("오늘 방문", len(today_visits))
    c4.metric("기록 검토 대기", int((notes["reviewed"]==0).sum()) if not notes.empty else 0)
    st.subheader("최근 방문 일정")
    if visits.empty:
        st.info("아직 등록된 방문 일정이 없습니다. '방문 일정·배정 에이전트'에서 시범 일정을 등록하세요.")
    else:
        view = qdf("""SELECT v.id, c.name AS 어르신, g.name AS 요양보호사,
                      v.visit_date AS 날짜, v.start_time AS 시작, v.end_time AS 종료,
                      v.status AS 상태
                      FROM visits v JOIN clients c ON c.id=v.client_id
                      LEFT JOIN caregivers g ON g.id=v.caregiver_id
                      ORDER BY v.visit_date DESC, v.start_time DESC LIMIT 15""")
        st.dataframe(view, use_container_width=True, hide_index=True)
    st.info("시범 운영 원칙: 실제 개인정보 대신 가상 데이터를 사용하고, 모든 일정은 담당자가 확인 후 확정합니다.")

elif menu == "어르신 관리":
    st.subheader("어르신 등록")
    with st.form("client_form", clear_on_submit=True):
        name = st.text_input("표시명 (시연 시 가상 이름 권장)")
        area = st.text_input("생활권", placeholder="예: 오산시 대원동")
        days = st.multiselect("희망 요일", ["월","화","수","목","금","토","일"])
        pref = st.text_input("희망 시간대", "09:00-11:00")
        notes = st.text_area("업무상 참고사항 (민감한 건강정보 입력 금지)")
        ok = st.form_submit_button("어르신 등록")
        if ok:
            if not name.strip() or not area.strip():
                st.error("표시명과 생활권을 입력하세요.")
            else:
                execute("INSERT INTO clients(name,area,preferred_days,preferred_time,notes) VALUES(?,?,?,?,?)",
                        (name.strip(),area.strip(),",".join(days),pref,notes.strip()))
                st.success("등록했습니다.")
    st.subheader("등록 현황")
    st.dataframe(qdf("SELECT id,name,area,preferred_days,preferred_time,active FROM clients ORDER BY id"),
                 use_container_width=True, hide_index=True)
    with st.form("client_deactivate"):
        cid = st.number_input("비활성화할 어르신 ID", min_value=1, step=1)
        if st.form_submit_button("비활성화"):
            execute("UPDATE clients SET active=0 WHERE id=?", (int(cid),))
            st.success("비활성화 처리했습니다.")

elif menu == "요양보호사 관리":
    st.subheader("요양보호사 등록")
    with st.form("staff_form", clear_on_submit=True):
        name = st.text_input("요양보호사 표시명")
        area = st.text_input("활동 생활권")
        days = st.multiselect("근무 가능 요일", ["월","화","수","목","금","토","일"])
        c1,c2 = st.columns(2)
        start = c1.time_input("근무 시작", time(9,0))
        end = c2.time_input("근무 종료", time(18,0))
        skills = st.text_input("업무 경험·역량 (참고)")
        if st.form_submit_button("요양보호사 등록"):
            if not name.strip() or not area.strip() or start >= end:
                st.error("이름·생활권 및 올바른 근무시간을 확인하세요.")
            else:
                execute("INSERT INTO caregivers(name,area,available_days,start_time,end_time,skills) VALUES(?,?,?,?,?,?)",
                        (name.strip(),area.strip(),",".join(days),start.strftime("%H:%M"),end.strftime("%H:%M"),skills))
                st.success("등록했습니다.")
    st.subheader("인력 현황")
    st.dataframe(qdf("SELECT id,name,area,available_days,start_time,end_time,skills,active FROM caregivers"),
                 use_container_width=True, hide_index=True)

elif menu == "방문 일정·배정 에이전트":
    st.subheader("① 방문 요청 등록")
    clients = qdf("SELECT id,name,area,preferred_days FROM clients WHERE active=1")
    if clients.empty:
        st.warning("먼저 어르신을 등록하세요.")
    else:
        with st.form("visit_form", clear_on_submit=False):
            selected = st.selectbox("어르신", clients["id"].tolist(),
                format_func=lambda x: f"{clients.loc[clients.id==x,'name'].iloc[0]} ({clients.loc[clients.id==x,'area'].iloc[0]})")
            vdate = st.date_input("방문 날짜", date.today()+timedelta(days=1))
            c1,c2 = st.columns(2)
            start = c1.time_input("시작 시간", time(9,0))
            end = c2.time_input("종료 시간", time(11,0))
            req = st.text_area("요청사항 (가상 데이터만 입력)")
            submitted = st.form_submit_button("배정 후보 찾기")
            if submitted:
                if start >= end:
                    st.error("종료시간은 시작시간 이후여야 합니다.")
                else:
                    st.session_state["pending_visit"] = {
                        "client_id":int(selected), "visit_date":vdate.isoformat(),
                        "start":start.strftime("%H:%M"), "end":end.strftime("%H:%M"),
                        "request":req
                    }
    pending = st.session_state.get("pending_visit")
    if pending:
        st.subheader("② AI 배정 후보 및 규칙검사")
        recs = recommend_caregivers(pending["client_id"],pending["visit_date"],pending["start"],pending["end"])
        if recs:
            rdf = pd.DataFrame(recs)
            st.dataframe(rdf[["요양보호사","적합도(참고)","추천 사유"]], use_container_width=True, hide_index=True)
            chosen = st.selectbox("담당자가 선택할 요양보호사 ID", [r["ID"] for r in recs],
                                  format_func=lambda x: next(r["요양보호사"] for r in recs if r["ID"]==x))
            if st.button("담당자 검토 후 일정 확정"):
                if caregiver_conflicts(chosen,pending["visit_date"],pending["start"],pending["end"]):
                    st.error("저장 직전 일정 충돌이 확인되었습니다. 다시 배정하세요.")
                else:
                    execute("""INSERT INTO visits(client_id,caregiver_id,visit_date,start_time,end_time,status,request_note,created_at)
                               VALUES(?,?,?,?,?,'확정',?,?)""",
                            (pending["client_id"],chosen,pending["visit_date"],pending["start"],pending["end"],
                             pending["request"],datetime.now().isoformat(timespec="seconds")))
                    st.success("담당자 승인으로 일정이 확정되었습니다.")
                    st.session_state.pop("pending_visit",None)
        else:
            st.warning("조건에 맞는 배정 후보가 없습니다. 날짜·시간·근무 가능 요일·기존 일정을 확인하세요.")
    st.subheader("③ 전체 일정")
    st.dataframe(qdf("""SELECT v.id,c.name AS 어르신,g.name AS 요양보호사,
                       v.visit_date AS 날짜,v.start_time AS 시작,v.end_time AS 종료,v.status AS 상태
                       FROM visits v JOIN clients c ON c.id=v.client_id
                       LEFT JOIN caregivers g ON g.id=v.caregiver_id
                       ORDER BY v.visit_date,v.start_time"""), use_container_width=True, hide_index=True)

elif menu == "방문기록 에이전트":
    st.subheader("방문기록 초안 생성")
    clients = qdf("SELECT id,name FROM clients WHERE active=1")
    staff = qdf("SELECT id,name FROM caregivers WHERE active=1")
    if not clients.empty and not staff.empty:
        with st.form("note_form"):
            client_id = st.selectbox("어르신",clients.id.tolist(),
                format_func=lambda x: clients.loc[clients.id==x,"name"].iloc[0])
            staff_id = st.selectbox("작성 요양보호사",staff.id.tolist(),
                format_func=lambda x: staff.loc[staff.id==x,"name"].iloc[0])
            vdate = st.date_input("방문일",date.today())
            raw = st.text_area("방문 후 실제로 확인한 사실을 기록 (가상 데이터만)",height=150)
            make = st.form_submit_button("AI 기록 초안 생성")
        if make:
            if not raw.strip():
                st.error("기록 원문을 입력하세요.")
            else:
                summary, label = llm_text("방문기록 요약",raw)
                st.session_state["note_preview"] = (client_id,staff_id,vdate.isoformat(),raw,summary)
                st.info(label)
                st.text_area("검토할 요약 초안",summary,height=180)
        if "note_preview" in st.session_state:
            if st.button("작성자가 확인하고 기록 저장"):
                cid,sid,vd,rawtxt,summ = st.session_state["note_preview"]
                execute("""INSERT INTO care_notes(client_id,caregiver_id,visit_date,raw_note,summary,created_at)
                           VALUES(?,?,?,?,?,?)""",(cid,sid,vd,rawtxt,summ,datetime.now().isoformat(timespec="seconds")))
                st.session_state.pop("note_preview",None)
                st.success("검토대기 상태로 저장했습니다.")
    st.subheader("기록 검토 현황")
    notes = qdf("""SELECT n.id,c.name AS 어르신,g.name AS 요양보호사,n.visit_date AS 방문일,
                   n.summary AS 요약,n.reviewed AS 검토완료
                   FROM care_notes n JOIN clients c ON c.id=n.client_id
                   LEFT JOIN caregivers g ON g.id=n.caregiver_id ORDER BY n.id DESC""")
    st.dataframe(notes, use_container_width=True, hide_index=True)
    if not notes.empty:
        nid = st.number_input("검토 완료 처리할 기록 ID",min_value=1,step=1)
        if st.button("사회복지사/관리자 검토 완료"):
            execute("UPDATE care_notes SET reviewed=1 WHERE id=?",(int(nid),))
            st.success("검토 상태를 변경했습니다.")

elif menu == "상담관리 에이전트":
    st.subheader("상담 문의 등록 및 요약")
    with st.form("inquiry_form"):
        label = st.text_input("문의자 표시명 (가명)")
        channel = st.selectbox("접수 채널",["전화","홈페이지","방문","문자","기관소개"])
        inquiry = st.text_area("상담 내용 (개인 식별정보·상세 의료정보 제외)",height=130)
        if st.form_submit_button("상담 요약 초안 생성"):
            if inquiry.strip():
                summary, status = llm_text("상담 문의 요약",inquiry)
                st.session_state["inq_preview"]=(label,channel,inquiry,summary)
                st.info(status)
                st.text_area("요약 초안",summary,height=160)
            else:
                st.error("상담 내용을 입력하세요.")
    if "inq_preview" in st.session_state:
        if st.button("담당자 확인 후 상담 저장"):
            label,channel,inquiry,summary=st.session_state["inq_preview"]
            execute("INSERT INTO inquiries(contact_label,channel,inquiry,summary,created_at) VALUES(?,?,?,?,?)",
                    (label,channel,inquiry,summary,datetime.now().isoformat(timespec="seconds")))
            st.session_state.pop("inq_preview",None)
            st.success("상담을 저장했습니다.")
    st.subheader("상담 목록")
    st.dataframe(qdf("SELECT id,contact_label AS 문의자,channel AS 채널,summary AS 요약,status AS 상태 FROM inquiries ORDER BY id DESC"),
                 use_container_width=True,hide_index=True)

elif menu == "운영 리포트":
    st.subheader("운영 현황")
    visits = qdf("SELECT * FROM visits")
    clients = qdf("SELECT * FROM clients WHERE active=1")
    staff = qdf("SELECT * FROM caregivers WHERE active=1")
    notes = qdf("SELECT * FROM care_notes")
    c1,c2,c3 = st.columns(3)
    c1.metric("누적 방문일정",len(visits))
    c2.metric("활동 이용자",len(clients))
    c3.metric("활동 요양보호사",len(staff))
    if not visits.empty:
        visits["visit_date"]=pd.to_datetime(visits["visit_date"])
        by_month=visits.groupby(visits["visit_date"].dt.to_period("M")).size().rename("방문 일정 수")
        st.bar_chart(by_month)
    st.markdown("#### 월간 운영 요약 초안")
    report = (
        f"활동 이용자 {len(clients)}명, 활동 요양보호사 {len(staff)}명, "
        f"누적 등록 일정 {len(visits)}건, 방문기록 {len(notes)}건입니다. "
        "실제 급여비용·인건비·법정부담금·임차료 자료를 연결하기 전에는 매출이나 이익을 추정하지 않습니다."
    )
    st.info(report)
    st.download_button("운영 요약 다운로드",report.encode("utf-8"),
                       file_name="효도온AI_운영요약.txt",mime="text/plain")

else:
    st.subheader("시제품 설정 및 필수 주의사항")
    st.markdown("""
**AI API 연결(선택사항)**

- 환경변수 `OPENAI_API_KEY`에 API 키를 설정하면 방문기록·상담 요약 초안에 API를 사용할 수 있습니다.
- 키가 없으면 프로그램 내 규칙 기반 초안 기능으로 실행됩니다.
- API를 연결하더라도 실명, 주민등록번호, 상세 진료기록 등 민감정보를 전송하지 마세요.

**실제 운영 전 필수 개발 항목**

1. 직원별 로그인, 역할 기반 접근통제, 다중인증
2. 데이터 암호화, 백업·복구, 접속·수정 감사로그
3. 개인정보 처리방침, 동의, 보유기간·파기, 위탁관리
4. 장기요양기관 업무·기록·급여제공 기준에 대한 전문가 검증
5. 문자·알림톡, 전자서명, 청구·회계 시스템 연동 검증
6. 모바일 화면, 장애 대응, 보안 취약점 점검

**안전 경계**

- AI는 진단, 투약, 응급상황 판단, 급여 적격성 판정, 법정 청구를 자동 결정하지 않습니다.
- 일정 추천은 근무 가능 요일·시간 및 등록된 일정 충돌을 검사하는 기초 기능입니다.
- 최종 배정·기록 확정·보호자 통보는 권한 있는 담당자가 승인해야 합니다.
- 이 시제품은 실제 장기요양기관의 법정 전산시스템이나 인증된 청구 프로그램이 아닙니다.
""")
    st.code("pip install -r requirements.txt\nstreamlit run app.py", language="bash")

st.divider()
st.caption("효도온 AI 시제품 | 실제 서비스 적용 전 개인정보·보안·노무·장기요양 법령 및 지정기준 검토 필요")
