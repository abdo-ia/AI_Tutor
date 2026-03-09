import re
import os
import sqlite3
from datetime import datetime

import streamlit as st
import requests
from pypdf import PdfReader

# ================== CONFIG ==================
HF_API_URL = "https://router.huggingface.co/v1/chat/completions"
DEFAULT_MODEL = "meta-llama/Meta-Llama-3-8B-Instruct"

# ✅ Clé cachée "backend" (recommandé: Streamlit secrets ou env var)
# 1) Streamlit Cloud: secrets.toml -> HF_TOKEN_BACKEND="hf_xxx"
# 2) Local: export HF_TOKEN_BACKEND="hf_xxx"
# IMPORTANT: cette ligne ne doit PAS planter même si secrets.toml n'existe pas
try:
    HF_TOKEN_BACKEND = st.secrets.get("HF_TOKEN_BACKEND", "")
except Exception:
    HF_TOKEN_BACKEND = ""
HF_TOKEN_BACKEND = HF_TOKEN_BACKEND or os.getenv("HF_TOKEN_BACKEND", "")

# ================== DB HELPERS ==================
DB_PATH = "users.db"

def db_conn():
    return sqlite3.connect(DB_PATH, check_same_thread=False)

def table_columns(conn, table_name: str):
    c = conn.cursor()
    c.execute(f"PRAGMA table_info({table_name})")
    return [row[1] for row in c.fetchall()]  # column names

def ensure_schema():
    """
    ✅ MIGRATION PRO:
    Si tu avais une ancienne DB où courses = (subject, chapter, ...),
    cette fonction détecte et recrée la table courses avec (subject_name, chapter_name, ...).
    """
    conn = db_conn()
    c = conn.cursor()

    # Si table courses n'existe pas, rien à migrer
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='courses'")
    exists = c.fetchone()

    if exists:
        cols = table_columns(conn, "courses")
        # Ancien schéma typique: subject + chapter
        if ("subject" in cols and "chapter" in cols) and ("subject_name" not in cols and "chapter_name" not in cols):
            # On renomme l'ancienne table et on recrée la nouvelle
            c.execute("ALTER TABLE courses RENAME TO courses_old")

            # Nouvelle table (schéma attendu par ton code)
            c.execute("""
            CREATE TABLE IF NOT EXISTS courses(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_name TEXT,
                chapter_name TEXT,
                content TEXT,
                updated_at TEXT,
                UNIQUE(subject_name, chapter_name)
            )
            """)

            # On essaye de récupérer les données de l'ancienne table si possible
            # (subject -> subject_name, chapter -> chapter_name)
            c.execute("""
                INSERT OR IGNORE INTO courses(subject_name, chapter_name, content, updated_at)
                SELECT subject, chapter, content, COALESCE(updated_at, '')
                FROM courses_old
            """)

            # On peut supprimer l'ancienne table
            c.execute("DROP TABLE courses_old")

            conn.commit()

    conn.close()

def init_db():
    conn = db_conn()
    c = conn.cursor()

    # USERS (auth + rôles)
    c.execute("""
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE,
        password TEXT,
        role TEXT
    )
    """)

    # MATIERES
    c.execute("""
    CREATE TABLE IF NOT EXISTS subjects(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE
    )
    """)

    # CHAPITRES
    c.execute("""
    CREATE TABLE IF NOT EXISTS chapters(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject_name TEXT,
        name TEXT,
        UNIQUE(subject_name, name)
    )
    """)

    # COURS (texte extrait PDF stocké)
    c.execute("""
    CREATE TABLE IF NOT EXISTS courses(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject_name TEXT,
        chapter_name TEXT,
        content TEXT,
        updated_at TEXT,
        UNIQUE(subject_name, chapter_name)
    )
    """)

    # EXERCICES (texte)
    c.execute("""
    CREATE TABLE IF NOT EXISTS exercises(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject_name TEXT,
        chapter_name TEXT,
        content TEXT,
        created_at TEXT
    )
    """)

    # QCM (texte brut, format strict)
    c.execute("""
    CREATE TABLE IF NOT EXISTS qcms(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject_name TEXT,
        chapter_name TEXT,
        qcm_text TEXT,
        created_at TEXT,
        UNIQUE(subject_name, chapter_name)
    )
    """)

    # SCORES (progression)
    c.execute("""
    CREATE TABLE IF NOT EXISTS scores(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        subject_name TEXT,
        chapter_name TEXT,
        score INTEGER,
        total INTEGER,
        ratio REAL,
        created_at TEXT
    )
    """)

    # seed users
    default_users = [
        ("eleve1", "1234", "eleve"),
        ("prof1", "1234", "prof"),
        ("admin1", "1234", "admin"),
    ]
    for u in default_users:
        try:
            c.execute("INSERT INTO users(username,password,role) VALUES (?,?,?)", u)
        except:
            pass

    # seed subjects
    for s in ["Mathématiques", "Informatique"]:
        try:
            c.execute("INSERT INTO subjects(name) VALUES (?)", (s,))
        except:
            pass

    # seed chapters
    default_chapters = {
        "Mathématiques": ["Loi normale", "Loi binomiale", "Bayes", "Matrices"],
        "Informatique": ["Langage C", "Python", "POO", "SQL", "Réseaux"],
    }
    for sub, chs in default_chapters.items():
        for ch in chs:
            try:
                c.execute("INSERT INTO chapters(subject_name,name) VALUES (?,?)", (sub, ch))
            except:
                pass

    conn.commit()
    conn.close()

# 1) init DB
init_db()
# 2) migration PRO si DB ancienne
ensure_schema()

# ================== AUTH ==================
def check_login(username: str, password: str):
    conn = db_conn()
    c = conn.cursor()
    c.execute("SELECT role FROM users WHERE username=? AND password=?", (username, password))
    r = c.fetchone()
    conn.close()
    return r[0] if r else None

def create_user(username: str, password: str, role: str = "eleve"):
    conn = db_conn()
    c = conn.cursor()
    try:
        c.execute("INSERT INTO users(username,password,role) VALUES (?,?,?)", (username, password, role))
        conn.commit()
        ok = True
        msg = "✅ Compte créé. Tu peux te connecter."
    except sqlite3.IntegrityError:
        ok = False
        msg = "❌ Username déjà existant."
    finally:
        conn.close()
    return ok, msg

# ================== DATA ACCESS ==================
def list_subjects():
    conn = db_conn()
    c = conn.cursor()
    c.execute("SELECT name FROM subjects ORDER BY name ASC")
    rows = [r[0] for r in c.fetchall()]
    conn.close()
    return rows

def list_chapters(subject_name: str):
    conn = db_conn()
    c = conn.cursor()
    c.execute("SELECT name FROM chapters WHERE subject_name=? ORDER BY name ASC", (subject_name,))
    rows = [r[0] for r in c.fetchall()]
    conn.close()
    return rows

def upsert_course_text(subject_name: str, chapter_name: str, content: str):
    conn = db_conn()
    c = conn.cursor()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute("DELETE FROM courses WHERE subject_name=? AND chapter_name=?", (subject_name, chapter_name))
    c.execute("INSERT INTO courses(subject_name,chapter_name,content,updated_at) VALUES (?,?,?,?)",
              (subject_name, chapter_name, content, now))
    conn.commit()
    conn.close()

def get_course_text(subject_name: str, chapter_name: str):
    conn = db_conn()
    c = conn.cursor()
    c.execute("SELECT content FROM courses WHERE subject_name=? AND chapter_name=?", (subject_name, chapter_name))
    r = c.fetchone()
    conn.close()
    return r[0] if r else ""

def add_exercise(subject_name: str, chapter_name: str, content: str):
    conn = db_conn()
    c = conn.cursor()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute("INSERT INTO exercises(subject_name,chapter_name,content,created_at) VALUES (?,?,?,?)",
              (subject_name, chapter_name, content, now))
    conn.commit()
    conn.close()

def list_exercises(subject_name: str, chapter_name: str):
    conn = db_conn()
    c = conn.cursor()
    c.execute("""
        SELECT id, content, created_at
        FROM exercises
        WHERE subject_name=? AND chapter_name=?
        ORDER BY id DESC
    """, (subject_name, chapter_name))
    rows = c.fetchall()
    conn.close()
    return rows

def upsert_qcm(subject_name: str, chapter_name: str, qcm_text: str):
    conn = db_conn()
    c = conn.cursor()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute("DELETE FROM qcms WHERE subject_name=? AND chapter_name=?", (subject_name, chapter_name))
    c.execute("INSERT INTO qcms(subject_name,chapter_name,qcm_text,created_at) VALUES (?,?,?,?)",
              (subject_name, chapter_name, qcm_text, now))
    conn.commit()
    conn.close()

def get_qcm(subject_name: str, chapter_name: str):
    conn = db_conn()
    c = conn.cursor()
    c.execute("SELECT qcm_text FROM qcms WHERE subject_name=? AND chapter_name=?", (subject_name, chapter_name))
    r = c.fetchone()
    conn.close()
    return r[0] if r else ""

def save_score(username: str, subject_name: str, chapter_name: str, score: int, total: int):
    conn = db_conn()
    c = conn.cursor()
    ratio = (score / total) if total else 0.0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute("""
        INSERT INTO scores(username,subject_name,chapter_name,score,total,ratio,created_at)
        VALUES (?,?,?,?,?,?,?)
    """, (username, subject_name, chapter_name, score, total, ratio, now))
    conn.commit()
    conn.close()

def get_scores_by_user(username: str):
    conn = db_conn()
    c = conn.cursor()
    c.execute("""
        SELECT subject_name, chapter_name, score, total, ratio, created_at
        FROM scores WHERE username=?
        ORDER BY id ASC
    """, (username,))
    rows = c.fetchall()
    conn.close()
    return rows

def get_scores_all():
    conn = db_conn()
    c = conn.cursor()
    c.execute("""
        SELECT username, subject_name, chapter_name, score, total, ratio, created_at
        FROM scores
        ORDER BY id DESC
    """)
    rows = c.fetchall()
    conn.close()
    return rows

# ================== PDF ==================
def extract_pdf_text(pdf_file) -> str:
    text = ""
    reader = PdfReader(pdf_file)
    for page in reader.pages:
        t = page.extract_text()
        if t:
            text += t + "\n"
    return text.strip()

# ================== IA ==================
def ask_ai(prompt: str, api_key: str, model_name: str) -> str:
    if not api_key:
        return "❌ Clé HF manquante."

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.4,
        "max_tokens": 900
    }
    try:
        r = requests.post(HF_API_URL, headers=headers, json=payload, timeout=60)
    except Exception as e:
        return f"❌ Erreur réseau : {e}"

    if r.status_code != 200:
        return f"❌ Erreur API ({r.status_code}) : {r.text}"

    try:
        return r.json()["choices"][0]["message"]["content"]
    except:
        return f"❌ Réponse invalide : {r.text}"

# ================== QCM PARSER ==================
def parse_qcm(text: str):
    """
    Format attendu:
    Question 1: ...
    A) ...
    B) ...
    C) ...
    D) ...
    Réponse: A
    """
    items = []
    blocks = re.split(r"\bQuestion\s+\d+\s*:\s*", text)

    for blk in blocks[1:]:
        mR = re.search(r"Réponse\s*:\s*([ABCD])", blk)
        if not mR:
            continue

        def cut(a, b):
            m = re.search(rf"{a}\)\s*(.*?)(?={b}\)|Réponse|$)", blk, re.S)
            return m.group(1).strip() if m else ""

        q_only = re.split(r"A\)", blk)[0].strip()

        items.append({
            "question": q_only,
            "options": {"A": cut("A", "B"), "B": cut("B", "C"), "C": cut("C", "D"), "D": cut("D", "R")},
            "correct": mR.group(1)
        })
    return items
# =====================================================
# ================= LOGIN (UDJ STYLE) =================
# =====================================================

# ⚠️ IMPORTANT : st.set_page_config doit être appelé 1 seule fois dans tout ton app.py
# Mets-le tout en haut du fichier (avant tout st.*), ou laisse ici si tu n'en as pas ailleurs.
st.set_page_config(page_title="EduMentor", layout="centered")

UDJ_LOGO_URL = "https://upload.wikimedia.org/wikipedia/commons/thumb/8/8f/Universite_de_Djibouti_logo.png/512px-Universite_de_Djibouti_logo.png"

if "logged_in" not in st.session_state:
    st.session_state.logged_in = False

if not st.session_state.logged_in:

    # ===== STYLE CSS =====
    st.markdown("""
    <style>
    /* Fond beige */
    [data-testid="stAppViewContainer"]{
        background: #f7e5b8;
    }

    /* On cache le header Streamlit si tu veux un rendu propre */
    header {visibility: hidden;}
    footer {visibility: hidden;}

    /* Carte blanche */
    .login-card {
        max-width: 460px;
        margin: auto;
        margin-top: 35px;
        padding: 35px 35px 30px 35px;
        border-radius: 14px;
        background: white;
        box-shadow: 0 10px 30px rgba(0,0,0,0.12);
        text-align: center;
    }

    .login-title {
        font-size: 34px;
        font-weight: 800;
        margin-top: 12px;
        margin-bottom: 22px;
        color: #111;
    }

    .login-subtitle{
        font-size: 14px;
        color: #666;
        margin-top: -14px;
        margin-bottom: 22px;
    }

    /* Inputs gris comme image */
    .stTextInput input {
        background: #efefef !important;
        border-radius: 10px !important;
        border: none !important;
        height: 46px !important;
        padding-left: 12px !important;
    }

    /* Bouton beige */
    .stButton button {
        background: #f3e7c2 !important;
        color: #111 !important;
        font-weight: 800 !important;
        border-radius: 10px !important;
        border: none !important;
        height: 46px !important;
        width: 100% !important;
    }
    .stButton button:hover {
        background: #eddcaa !important;
        color: #111 !important;
    }

    /* Petits textes */
    .hint {
        margin-top: 14px;
        font-size: 12px;
        color: #777;
    }
    </style>
    """, unsafe_allow_html=True)

    # ===== CARD START =====
    st.markdown('<div class="login-card">', unsafe_allow_html=True)

    # Logo UDJ (lien direct)
    st.image(UDJ_LOGO_URL, width=160)

    st.markdown('<div class="login-title">Student Login</div>', unsafe_allow_html=True)
    st.markdown('<div class="login-subtitle">Université de Djibouti — EduMentor</div>', unsafe_allow_html=True)

    # Form
    username = st.text_input("Username", placeholder="Enter username")
    password = st.text_input("Password", type="password", placeholder="Enter password")

    if st.button("Log In"):
        role = check_login(username, password)

        if role:
            st.session_state.logged_in = True
            st.session_state.username = username
            st.session_state.role = role
            st.rerun()
        else:
            st.error("❌ Username ou mot de passe incorrect")

    st.markdown('<div class="hint">💡 Utilise les comptes: eleve1 / prof1 / admin1 (mot de passe: 1234)</div>', unsafe_allow_html=True)

    # ===== CARD END =====
    st.markdown("</div>", unsafe_allow_html=True)

    st.stop()
# =====================================================
# ================== APP HEADER =======================
# =====================================================
st.title("EduMentor : Plateforme IA de Soutien")

st.sidebar.write(f"👤 {st.session_state.username}")
st.sidebar.write(f"Rôle : {st.session_state.role}")

if st.sidebar.button("Déconnexion"):
    st.session_state.clear()
    st.rerun()

# ================== SERVICE IA (acteur externe) ==================
# Admin/Prof peuvent saisir token; élève utilise backend secret/env (caché).
if st.session_state.role in ["admin", "prof"]:
    api_key = st.sidebar.text_input("HF TOKEN (admin/prof)", type="password")
else:
    api_key = HF_TOKEN_BACKEND

model_name = st.sidebar.text_input("Modèle HF", value=DEFAULT_MODEL)

# ================== CHOIX MATIERE / CHAPITRE ==================
subjects = list_subjects()
if not subjects:
    subjects = ["Mathématiques", "Informatique"]

subject = st.sidebar.selectbox("Matière", subjects)

chapters = list_chapters(subject)
if not chapters:
    chapters = ["Chapitre 1"]

chapter = st.sidebar.selectbox("Chapitre", chapters)

# =====================================================
# ================== INTERFACE ELEVE ==================
# =====================================================
if st.session_state.role == "eleve":
    st.header("🎓 Interface Élève")

    # 🎓 Fonctionnalités Élève :
    # ✔ Authentification: Se connecter / S'inscrire
    # ✔ Apprentissage: choisir matière/chapitre + consulter cours + explication IA
    # ✔ Évaluation: exercices + passer QCM
    # ✔ Suivi: score + progression

    menu = st.sidebar.radio("Menu Élève", [
        "📘 Consulter le cours",
        "🤖 Demander une explication IA",
        "✏️ Exercices",
        "🧠 Passer un QCM",
        "📊 Voir mon score",
        "📈 Ma progression"
    ])

    course_text = get_course_text(subject, chapter)

    if menu == "📘 Consulter le cours":
        st.subheader("📘 Cours")
        if not course_text:
            st.warning("⚠️ Le professeur n’a pas encore ajouté le cours pour ce chapitre.")
        else:
            st.write(course_text[:4000] + ("..." if len(course_text) > 4000 else ""))

    if menu == "🤖 Demander une explication IA":
        st.subheader("🤖 Explication IA (à partir du cours du prof)")
        if not course_text:
            st.warning("⚠️ Aucun cours disponible. Attends que le prof ajoute le PDF.")
        else:
            q = st.text_input("Ta question")
            if st.button("Expliquer"):
                prompt = f"""
Tu es un PROFESSEUR et tu expliques à un DÉBUTANT.
- mots très simples
- étape par étape
- exemples faciles
- conclusion courte

Matière: {subject}
Chapitre: {chapter}

Cours officiel:
{course_text[:4000]}

Réponds UNIQUEMENT avec ce cours.

Question:
{q}
""".strip()
                st.write(ask_ai(prompt, api_key, model_name))

    if menu == "✏️ Exercices":
        st.subheader("✏️ Exercices (du professeur)")
        ex_rows = list_exercises(subject, chapter)
        if not ex_rows:
            st.info("Aucun exercice ajouté par le professeur.")
        else:
            for ex_id, content, dt in ex_rows:
                with st.expander(f"Exercice #{ex_id} — {dt}"):
                    st.write(content)

    if menu == "🧠 Passer un QCM":
        st.subheader("🧠 QCM")

        # ✅ l’élève ne génère PAS : il charge le QCM du prof depuis la DB
        qcm_text = get_qcm(subject, chapter)
        if qcm_text:
            st.session_state.qcm_items = parse_qcm(qcm_text)
        else:
            st.warning("⚠️ Aucun QCM ajouté par le professeur.")
            st.stop()

        if not st.session_state.get("qcm_items"):
            st.error("❌ Le QCM stocké n’a pas un format correct.")
            st.stop()

        answers = {}
        for i, item in enumerate(st.session_state.qcm_items, 1):
            st.write(f"### Question {i}")
            st.write(item["question"])

            options = [
                f"A) {item['options']['A']}",
                f"B) {item['options']['B']}",
                f"C) {item['options']['C']}",
                f"D) {item['options']['D']}",
            ]
            choice = st.radio(f"Choix Q{i}", options, key=f"eleve_q{i}")
            answers[i] = choice[0]

        if st.button("✅ Valider le QCM"):
            score = 0
            total = len(st.session_state.qcm_items)

            for i, item in enumerate(st.session_state.qcm_items, 1):
                if answers[i] == item["correct"]:
                    score += 1

            save_score(st.session_state.username, subject, chapter, score, total)
            st.success(f"QCM soumis ✔️ | Score: {score}/{total}")

    if menu == "📊 Voir mon score":
        st.subheader("📊 Historique des scores")
        rows = get_scores_by_user(st.session_state.username)
        if not rows:
            st.info("Aucun QCM passé.")
        else:
            st.dataframe(
                [{"Matière": s, "Chapitre": ch, "Score": f"{sc}/{tot}", "Ratio": round(r, 2), "Date": dt}
                 for (s, ch, sc, tot, r, dt) in rows],
                use_container_width=True
            )

    if menu == "📈 Ma progression":
        st.subheader("📈 Progression (graphique)")
        rows = get_scores_by_user(st.session_state.username)
        if not rows:
            st.info("Passe un QCM pour voir ta progression.")
        else:
            ratios = [r[4] for r in rows]  # ratio
            st.line_chart(ratios, height=240)

# =====================================================
# ================== INTERFACE PROF ===================
# =====================================================
elif st.session_state.role == "prof":
    st.header("👨‍🏫 Interface Professeur")

    # 👨‍🏫 Fonctionnalités Prof :
    # ✔ Gestion contenu: cours (PDF) + chapitres + exercices + QCM
    # ✔ Suivi élèves: résultats + dashboard stats
    # ✔ IA pédagogique: générer explications

    menu = st.sidebar.radio("Menu Prof", [
        "📊 Dashboard (Stats)",
        "📚 Ajouter/Modifier cours (PDF)",
        "📌 Ajouter/Modifier chapitres",
        "✏️ Ajouter exercices",
        "🧠 Ajouter QCM",
        "🧾 Résultats des élèves",
        "🤖 IA pédagogique"
    ])

    if menu == "📊 Dashboard (Stats)":
        st.subheader("📊 Dashboard Prof")
        rows = get_scores_all()
        if not rows:
            st.info("Aucun score enregistré.")
        else:
            total_attempts = len(rows)
            avg_ratio = sum(r[5] for r in rows) / total_attempts if total_attempts else 0.0
            st.metric("Tentatives totales", total_attempts)
            st.metric("Moyenne générale", f"{avg_ratio*100:.1f}%")

    if menu == "📚 Ajouter/Modifier cours (PDF)":
        st.subheader("📚 Ajouter/Modifier cours (PDF)")
        up = st.file_uploader("Uploader le PDF du cours", type="pdf")
        if up:
            txt = extract_pdf_text(up)
            if not txt:
                st.error("❌ Impossible d’extraire le texte du PDF.")
            else:
                upsert_course_text(subject, chapter, txt)
                st.success(f"✅ Cours sauvegardé pour {subject} / {chapter}")

    if menu == "📌 Ajouter/Modifier chapitres":
        st.subheader("📌 Gestion des chapitres")
        new_ch = st.text_input("Nouveau chapitre")
        if st.button("➕ Ajouter chapitre"):
            if new_ch.strip():
                conn = db_conn()
                c = conn.cursor()
                try:
                    c.execute("INSERT INTO chapters(subject_name,name) VALUES (?,?)", (subject, new_ch.strip()))
                    conn.commit()
                    st.success("✅ Chapitre ajouté")
                    st.rerun()
                except:
                    st.warning("⚠️ Chapitre déjà existant ou erreur.")
                finally:
                    conn.close()

    if menu == "✏️ Ajouter exercices":
        st.subheader("✏️ Ajouter exercices")
        ex = st.text_area("Écris l’exercice ici (énoncé)")
        if st.button("➕ Ajouter exercice"):
            if ex.strip():
                add_exercise(subject, chapter, ex.strip())
                st.success("✅ Exercice ajouté")

    if menu == "🧠 Ajouter QCM":
        st.subheader("🧠 Ajouter QCM")
        st.info("Format conseillé:\nQuestion 1: ...\nA) ...\nB) ...\nC) ...\nD) ...\nRéponse: A\n")
        q = st.text_area("Colle le QCM (texte)")
        if st.button("💾 Sauvegarder QCM"):
            if q.strip():
                upsert_qcm(subject, chapter, q.strip())
                st.success("✅ QCM sauvegardé (les élèves pourront le passer)")

    if menu == "🧾 Résultats des élèves":
        st.subheader("🧾 Résultats des élèves")
        rows = get_scores_all()
        if not rows:
            st.info("Aucun score.")
        else:
            st.dataframe(
                [{"Élève": u, "Matière": sub, "Chapitre": ch, "Score": f"{sc}/{tot}",
                  "Ratio": f"{ratio*100:.1f}%", "Date": dt}
                 for (u, sub, ch, sc, tot, ratio, dt) in rows],
                use_container_width=True
            )

    if menu == "🤖 IA pédagogique":
        st.subheader("🤖 IA pédagogique")
        txt = st.text_input("Concept à expliquer")
        if st.button("Générer explication"):
            prompt = f"""
Tu es un professeur.
Explique à un débutant :
- simple
- étape par étape
- exemples faciles
Concept: {txt}
""".strip()
            st.write(ask_ai(prompt, api_key, model_name))

# =====================================================
# ================== INTERFACE ADMIN ==================
# =====================================================
elif st.session_state.role == "admin":
    st.header("👑 Interface Admin")

    # 👑 Fonctionnalités Admin :
    # ✔ Gestion users CRUD + rôles
    # ✔ Gestion matières CRUD

    menu = st.sidebar.radio("Menu Admin", ["👥 Gérer utilisateurs", "📚 Gérer matières"])

    if menu == "👥 Gérer utilisateurs":
        st.subheader("👥 Gestion des utilisateurs")
        conn = db_conn()
        c = conn.cursor()
        c.execute("SELECT id, username, role FROM users ORDER BY id ASC")
        users = c.fetchall()
        st.dataframe([{"id": i, "username": u, "role": r} for (i, u, r) in users], use_container_width=True)

        st.write("---")
        st.write("### ➕ Ajouter utilisateur")
        new_u = st.text_input("Username", key="adm_new_u")
        new_p = st.text_input("Password", key="adm_new_p")
        new_r = st.selectbox("Rôle", ["eleve", "prof", "admin"], key="adm_new_r")
        if st.button("Ajouter"):
            try:
                c.execute("INSERT INTO users(username,password,role) VALUES (?,?,?)", (new_u, new_p, new_r))
                conn.commit()
                st.success("✅ Ajouté")
                st.rerun()
            except:
                st.error("❌ Username déjà existant")
        conn.close()

    if menu == "📚 Gérer matières":
        st.subheader("📚 Gestion des matières")
        subs = list_subjects()
        st.write("### Matières existantes")
        st.write(subs)

        new_m = st.text_input("Nouvelle matière", key="adm_new_subject")
        if st.button("➕ Ajouter matière"):
            if new_m.strip():
                conn = db_conn()
                c = conn.cursor()
                try:
                    c.execute("INSERT INTO subjects(name) VALUES (?)", (new_m.strip(),))
                    conn.commit()
                    st.success("✅ Ajoutée")
                    st.rerun()
                except:
                    st.warning("⚠️ Matière déjà existante.")
                finally:
                    conn.close()

else:
    st.info("✅ Rôle non reconnu.")