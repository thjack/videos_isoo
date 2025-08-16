import os
from datetime import datetime
from typing import Optional, List

import streamlit as st
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
import validators

# ============================
# CONFIG & HELPERS
# ============================

# Preferir secretos en Streamlit Cloud (Settings → Secrets)
DB_URL = st.secrets.get("DATABASE_URL") or os.getenv("DATABASE_URL", "")
STORAGE_MODE = (st.secrets.get("STORAGE_MODE") or os.getenv("STORAGE_MODE") or "url").lower()
MEDIA_DIR = os.getenv("MEDIA_DIR", "media")

if not DB_URL:
    st.warning(
        "No encuentro DATABASE_URL. Configura st.secrets['DATABASE_URL'] en Streamlit Cloud\n"
        "o la variable de entorno DATABASE_URL con una cadena tipo postgres://user:pass@host/db"
    )

# Crear carpeta local para archivos si corresponde
if STORAGE_MODE == "file":
    os.makedirs(MEDIA_DIR, exist_ok=True)

@st.cache_resource(show_spinner=False)
def get_engine():
    return create_engine(DB_URL, pool_pre_ping=True)

@st.cache_resource(show_spinner=False)
def get_sessionmaker():
    engine = get_engine()
    return sessionmaker(bind=engine)

def run_ddl():
    engine = get_engine()
    with engine.begin() as conn:
        # Crear tablas si no existen (equivalente del schema.sql)
        conn.exec_driver_sql(
            """
            CREATE TABLE IF NOT EXISTS users (
              id SERIAL PRIMARY KEY,
              username TEXT UNIQUE NOT NULL,
              created_at TIMESTAMPTZ DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS videos (
              id SERIAL PRIMARY KEY,
              title TEXT NOT NULL,
              description TEXT,
              source_type TEXT NOT NULL CHECK (source_type IN ('url','file')),
              source_path TEXT NOT NULL,
              thumbnail_url TEXT,
              views BIGINT DEFAULT 0,
              uploader_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
              created_at TIMESTAMPTZ DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS tags (
              id SERIAL PRIMARY KEY,
              name TEXT UNIQUE NOT NULL
            );
            CREATE TABLE IF NOT EXISTS video_tags (
              video_id INTEGER REFERENCES videos(id) ON DELETE CASCADE,
              tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE,
              PRIMARY KEY (video_id, tag_id)
            );
            CREATE TABLE IF NOT EXISTS comments (
              id SERIAL PRIMARY KEY,
              video_id INTEGER REFERENCES videos(id) ON DELETE CASCADE,
              author TEXT NOT NULL,
              content TEXT NOT NULL,
              created_at TIMESTAMPTZ DEFAULT NOW()
            );
            """
        )

# ============================
# DATA ACCESS LAYER (DAL)
# ============================

def ensure_user(username: str) -> int:
    Session = get_sessionmaker()
    with Session() as s, s.begin():
        row = s.execute(text("SELECT id FROM users WHERE username=:u"), {"u": username}).mappings().first()
        if row:
            return row["id"]
        new_id = s.execute(text("INSERT INTO users(username) VALUES(:u) RETURNING id"), {"u": username}).scalar_one()
        return new_id

def upsert_tags(tag_names: List[str]) -> List[int]:
    ids = []
    Session = get_sessionmaker()
    with Session() as s, s.begin():
        for t in {t.strip().lower() for t in tag_names if t.strip()}:
            row = s.execute(text("SELECT id FROM tags WHERE name=:n"), {"n": t}).mappings().first()
            if row:
                ids.append(row["id"])
            else:
                new_id = s.execute(text("INSERT INTO tags(name) VALUES(:n) RETURNING id"), {"n": t}).scalar_one()
                ids.append(new_id)
    return ids

def add_video(title: str, description: str, source_type: str, source_path: str, tags: List[str], username: str,
              thumb: Optional[str] = None) -> int:
    uid = ensure_user(username)
    tag_ids = upsert_tags(tags)
    Session = get_sessionmaker()
    with Session() as s, s.begin():
        vid = s.execute(text(
            """
            INSERT INTO videos(title, description, source_type, source_path, thumbnail_url, uploader_id)
            VALUES(:t,:d,:st,:sp,:th,:uid) RETURNING id
            """
        ), {"t": title, "d": description, "st": source_type, "sp": source_path, "th": thumb, "uid": uid}).scalar_one()
        for tid in tag_ids:
            s.execute(text("INSERT INTO video_tags(video_id, tag_id) VALUES(:v,:t) ON CONFLICT DO NOTHING"), {"v": vid, "t": tid})
        return vid

def list_videos(q: Optional[str] = None, tag: Optional[str] = None):
    Session = get_sessionmaker()
    sql = (
        "SELECT v.id, v.title, v.description, v.source_type, v.source_path, v.thumbnail_url, v.views, v.created_at, u.username "
        "FROM videos v LEFT JOIN users u ON u.id=v.uploader_id"
    )
    params = {}
    filters = []
    if q:
        filters.append("(v.title ILIKE :q OR v.description ILIKE :q)")
        params["q"] = f"%{q}%"
    if tag:
        sql += " JOIN video_tags vt ON vt.video_id=v.id JOIN tags tg ON tg.id=vt.tag_id"
        filters.append("tg.name = :tag")
        params["tag"] = tag
    if filters:
        sql += " WHERE " + " AND ".join(filters)
    sql += " ORDER BY v.created_at DESC LIMIT 100"

    with Session() as s:
        return s.execute(text(sql), params).mappings().all()

def get_video(vid: int):
    Session = get_sessionmaker()
    with Session() as s:
        row = s.execute(text(
            "SELECT id, title, description, source_type, source_path, thumbnail_url, views, created_at FROM videos WHERE id=:i"
        ), {"i": vid}).mappings().first()
        return row

def increment_view(vid: int):
    Session = get_sessionmaker()
    with Session() as s, s.begin():
        s.execute(text("UPDATE videos SET views=views+1 WHERE id=:i"), {"i": vid})

def add_comment(vid: int, author: str, content: str):
    Session = get_sessionmaker()
    with Session() as s, s.begin():
        s.execute(text(
            "INSERT INTO comments(video_id, author, content) VALUES(:v,:a,:c)"
        ), {"v": vid, "a": author, "c": content})

def list_comments(vid: int):
    Session = get_sessionmaker()
    with Session() as s:
        return s.execute(text(
            "SELECT author, content, created_at FROM comments WHERE video_id=:v ORDER BY created_at DESC"
        ), {"v": vid}).mappings().all()

# ============================
# UI
# ============================

st.set_page_config(page_title="Mini YouTube", page_icon="▶️", layout="wide")

st.title("▶️ Mini YouTube – Streamlit + Postgres")
with st.sidebar:
    st.markdown("### Config")
    st.caption(f"Storage: **{STORAGE_MODE}** | Media dir: `{MEDIA_DIR}`")
    if DB_URL:
        st.success("Conectado a Postgres")
    else:
        st.error("Sin conexión a Postgres")

# Ensamblar DB
if DB_URL:
    try:
        run_ddl()
    except Exception as e:
        st.error(f"Error preparando DB: {e}")

# Tabs principales
browse_tab, upload_tab = st.tabs(["Explorar", "Subir video"])

with browse_tab:
    col1, col2 = st.columns([3, 1])
    with col2:
        q = st.text_input("Buscar", placeholder="título o descripción…")
        tag = st.text_input("Tag exacto", placeholder="ej. musica")
    with col1:
        st.subheader("Videos recientes")
        vids = list_videos(q=q, tag=tag)
        if not vids:
            st.info("Sin resultados.")
        for v in vids:
            with st.container(border=True):
                cols = st.columns([1, 4])
                thumb = v["thumbnail_url"] or ""
                if thumb:
                    cols[0].image(thumb, use_column_width=True)
                else:
                    cols[0].markdown("(sin miniatura)")
                with cols[1]:
                    st.markdown(f"### {v['title']}")
                    st.caption(f"por {v['username'] or 'anónimo'} • {datetime.fromisoformat(str(v['created_at'])).strftime('%Y-%m-%d')} • 👁 {v['views']}")
                    st.write(v["description"] or "")
                    if st.button("▶️ Reproducir", key=f"play-{v['id']}"):
                        st.session_state["current_video_id"] = v["id"]

    # Reproductor fijo abajo si hay video seleccionado
    vid_id = st.session_state.get("current_video_id")
    if vid_id:
        v = get_video(vid_id)
        if v:
            st.divider()
            st.subheader(f"Reproduciendo: {v['title']}")
            # Incrementar vista solo una vez por render
            if st.session_state.get(f"viewed-{vid_id}") is None:
                increment_view(vid_id)
                st.session_state[f"viewed-{vid_id}"] = True

            if v["source_type"] == "url":
                # Permite YouTube, MP4 públicos, etc.
                st.video(v["source_path"])
            else:
                # file local
                local_path = v["source_path"]
                if os.path.exists(local_path):
                    with open(local_path, "rb") as f:
                        st.video(f.read())
                else:
                    st.error("Archivo no disponible en este entorno.")

            st.markdown("#### Comentarios")
            with st.form(key=f"comment-{vid_id}"):
                author = st.text_input("Nombre", value="invitado")
                content = st.text_area("Comentario")
                submitted = st.form_submit_button("Publicar")
                if submitted:
                    if content.strip():
                        add_comment(vid_id, author, content.strip())
                        st.success("Comentario agregado")
                    else:
                        st.warning("Escribe un comentario")
            for c in list_comments(vid_id):
                st.markdown(f"**{c['author']}** · {datetime.fromisoformat(str(c['created_at'])).strftime('%Y-%m-%d %H:%M')}\n\n{c['content']}")

with upload_tab:
    st.subheader("Subir / Registrar video")
    st.caption("En Streamlit Cloud el disco es efímero; para demos usa URL públicas (YouTube o MP4). Para desarrollo local puedes almacenar archivos.")

    source_type = st.radio("Origen del video", ["url", "file"], horizontal=True, index=0 if STORAGE_MODE=="url" else 1)

    title = st.text_input("Título")
    description = st.text_area("Descripción")
    tags = st.text_input("Tags (separados por coma)")
    username = st.text_input("Usuario", value="admin")
    thumb = st.text_input("Miniatura (URL opcional)")

    source_path = None
    if source_type == "url":
        url = st.text_input("URL del video (YouTube o MP4 público)")
        if url and not validators.url(url):
            st.warning("URL inválida")
        else:
            source_path = url
    else:
        if STORAGE_MODE != "file":
            st.info("Para subir archivos, ejecuta localmente con STORAGE_MODE=file")
        uploaded = st.file_uploader("Archivo .mp4 (pequeño)", type=["mp4"])
        if uploaded is not None and STORAGE_MODE == "file":
            fname = f"{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{uploaded.name}"
            dest = os.path.join(MEDIA_DIR, fname)
            with open(dest, "wb") as f:
                f.write(uploaded.read())
            source_path = dest
            st.success(f"Guardado en {dest}")

    if st.button("Guardar video", type="primary"):
        try:
            if not title.strip():
                st.warning("Título requerido")
            elif source_type == "url" and not (source_path and validators.url(source_path)):
                st.warning("Proporciona una URL válida")
            elif source_type == "file" and not (source_path and os.path.exists(source_path)):
                st.warning("Sube un archivo válido")
            else:
                vid = add_video(
                    title=title.strip(),
                    description=description.strip(),
                    source_type=source_type,
                    source_path=source_path,
                    tags=(tags or "").split(","),
                    username=username.strip() or "admin",
                    thumb=thumb.strip() or None,
                )
                st.success(f"Video #{vid} guardado")
        except Exception as e:
            st.error(f"Error: {e}")