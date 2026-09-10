"""
Web Archive URL Analyzer
=========================
Aplikasi Streamlit untuk menganalisis, mengkategorikan, dan mengelola
daftar URL hasil scraping dari Web Archive, dengan penyimpanan di Supabase.
"""

import os
import re
from urllib.parse import urlparse
from datetime import datetime

import pandas as pd
import streamlit as st

try:
    from supabase import create_client, Client
except ImportError:
    create_client = None
    Client = None


# =============================================================================
# KONFIGURASI HALAMAN
# =============================================================================
st.set_page_config(
    page_title="Web Archive URL Analyzer",
    page_icon="🗂️",
    layout="wide",
)

TABLE_NAME = "archive_urls"

# Kategori ekstensi yang diakui aplikasi (sesuai spesifikasi)
KNOWN_CATEGORIES = ["txt", "php", "asp", "pdf", "xls", "ppt", "docs", "json", "html", "js", "css", "xml"]

# Peta dari ekstensi file mentah -> kategori yang ditampilkan
EXTENSION_CATEGORY_MAP = {
    "txt": "txt",
    "php": "php",
    "asp": "asp",
    "aspx": "asp",
    "pdf": "pdf",
    "xls": "xls",
    "xlsx": "xls",
    "xlsm": "xls",
    "ppt": "ppt",
    "pptx": "ppt",
    "doc": "docs",
    "docx": "docs",
    "json": "json",
    "html": "html",
    "js": "js",
    "css": "css",
    "xml": "xml",
}

CATEGORY_COLORS = {
    "txt": "#6B7280",
    "php": "#8B5CF6",
    "asp": "#3B82F6",
    "pdf": "#EF4444",
    "xls": "#10B981",
    "ppt": "#F59E0B",
    "docs": "#0EA5E9",
    "json": "#EC4899",
    "unknown": "#94A3B8",
}


# =============================================================================
# KONEKSI SUPABASE
# =============================================================================
@st.cache_resource(show_spinner=False)
def get_supabase_client():
    """Membuat client Supabase dari st.secrets atau environment variable."""
    if create_client is None:
        return None

    url = None
    key = None

    try:
        url = st.secrets.get("SUPABASE_URL")
        key = st.secrets.get("SUPABASE_KEY")
    except Exception:
        pass

    url = url or os.environ.get("SUPABASE_URL")
    key = key or os.environ.get("SUPABASE_KEY")

    if not url or not key:
        return None

    try:
        return create_client(url, key)
    except Exception as e:
        st.error(f"Gagal membuat koneksi Supabase: {e}")
        return None


def check_connection():
    client = get_supabase_client()
    if client is None:
        st.error(
            "⚠️ Koneksi Supabase belum dikonfigurasi.\n\n"
            "Tambahkan `SUPABASE_URL` dan `SUPABASE_KEY` pada "
            "`.streamlit/secrets.toml` atau sebagai environment variable."
        )
        st.stop()
    return client


# =============================================================================
# FUNGSI PARSING URL
# =============================================================================
def extract_extension(path: str) -> str:
    """Mengambil ekstensi file mentah dari path URL, tanpa titik, lowercase."""
    path = path.split("?")[0].split("#")[0]
    match = re.search(r"\.([a-zA-Z0-9]{1,6})$", path.rstrip("/"))
    if not match:
        return ""
    return match.group(1).lower()


def categorize_extension(raw_ext: str) -> str:
    """Mengelompokkan ekstensi mentah ke salah satu kategori yang dikenal."""
    if not raw_ext:
        return "unknown"
    return EXTENSION_CATEGORY_MAP.get(raw_ext, "unknown")


DOMAIN_PATTERN = re.compile(
    r"^(localhost|(\d{1,3}\.){3}\d{1,3}|[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+)(:\d+)?$"
)


def parse_url(raw_url: str):
    """
    Mengembalikan (domain, full_url, extension_category) dari satu baris URL.
    Baris yang tidak valid akan mengembalikan None.
    """
    raw_url = raw_url.strip()
    if not raw_url or " " in raw_url:
        return None

    if not re.match(r"^https?://", raw_url, re.IGNORECASE):
        raw_url = "http://" + raw_url

    try:
        parsed = urlparse(raw_url)
    except Exception:
        return None

    domain = parsed.netloc.lower()
    if domain.startswith("www."):
        domain = domain[4:]

    if not domain or not DOMAIN_PATTERN.match(domain):
        return None

    raw_ext = extract_extension(parsed.path)
    category = categorize_extension(raw_ext)

    return {
        "domain": domain,
        "full_url": raw_url,
        "extension": category,
    }


def parse_txt_content(text_content: str) -> pd.DataFrame:
    """Parsing seluruh isi file .txt (satu URL per baris) menjadi DataFrame."""
    lines = text_content.splitlines()
    records = []
    invalid_count = 0

    for line in lines:
        result = parse_url(line)
        if result is None:
            if line.strip():
                invalid_count += 1
            continue
        records.append(result)

    df = pd.DataFrame(records, columns=["domain", "full_url", "extension"])
    return df, invalid_count


# =============================================================================
# FUNGSI DATABASE
# =============================================================================
@st.cache_data(ttl=30, show_spinner=False)
def load_all_data(_client) -> pd.DataFrame:
    """Mengambil seluruh data dari tabel archive_urls (dengan pagination)."""
    all_rows = []
    page_size = 1000
    start = 0

    while True:
        resp = (
            _client.table(TABLE_NAME)
            .select("*")
            .range(start, start + page_size - 1)
            .execute()
        )
        rows = resp.data or []
        all_rows.extend(rows)
        if len(rows) < page_size:
            break
        start += page_size

    if not all_rows:
        return pd.DataFrame(columns=["id", "domain", "full_url", "extension", "created_at"])

    return pd.DataFrame(all_rows)


def insert_urls(client, df: pd.DataFrame, dedupe_against: pd.DataFrame = None, batch_size: int = 500):
    """Menyisipkan data URL ke Supabase secara batch."""
    if dedupe_against is not None and not dedupe_against.empty:
        existing_urls = set(dedupe_against["full_url"])
        df = df[~df["full_url"].isin(existing_urls)]

    df = df.drop_duplicates(subset=["full_url"])

    records = df.to_dict(orient="records")
    inserted = 0

    progress = st.progress(0.0, text="Menyimpan ke Supabase...")
    total_batches = max(1, (len(records) + batch_size - 1) // batch_size)

    for i in range(0, len(records), batch_size):
        batch = records[i : i + batch_size]
        if batch:
            try:
                client.table(TABLE_NAME).insert(batch).execute()
                inserted += len(batch)
            except Exception as e:
                progress.empty()
                st.error(
                    "❌ Gagal menyimpan ke Supabase.\n\n"
                    f"**Detail error:** `{e}`\n\n"
                    "Penyebab paling umum:\n"
                    "- **Row Level Security (RLS)** aktif di tabel tapi belum ada policy "
                    "yang mengizinkan insert. Nonaktifkan RLS untuk testing, atau buat "
                    "policy `FOR ALL TO anon USING (true) WITH CHECK (true)`.\n"
                    "- Kolom `domain`, `full_url`, atau `extension` bernilai kosong/NULL "
                    "padahal kolom tersebut `NOT NULL`.\n"
                    "- `SUPABASE_KEY` yang dipakai salah/expired."
                )
                raise
        progress.progress(min(1.0, (i + batch_size) / max(1, len(records))), text="Menyimpan ke Supabase...")

    progress.empty()
    return inserted, len(df)


def delete_by_domain(client, domain: str, batch_size: int = 500):
    """
    Menghapus semua baris untuk satu domain secara bertahap (per-batch)
    agar tidak memicu statement timeout pada domain dengan jumlah baris besar.
    """
    total_deleted = 0
    progress = st.progress(0.0, text="Mengambil daftar ID...")

    try:
        # Ambil semua ID milik domain ini terlebih dahulu (select cepat, sudah ada index)
        id_resp = (
            client.table(TABLE_NAME)
            .select("id")
            .eq("domain", domain)
            .execute()
        )
        ids = [row["id"] for row in (id_resp.data or [])]
    except Exception as e:
        progress.empty()
        st.error(f"❌ Gagal mengambil daftar ID untuk domain '{domain}'.\n\n**Detail error:** `{e}`")
        raise

    if not ids:
        progress.empty()
        return 0

    total = len(ids)
    try:
        for i in range(0, total, batch_size):
            batch_ids = ids[i : i + batch_size]
            client.table(TABLE_NAME).delete().in_("id", batch_ids).execute()
            total_deleted += len(batch_ids)
            progress.progress(
                min(1.0, total_deleted / total),
                text=f"Menghapus... ({total_deleted}/{total})",
            )
    except Exception as e:
        progress.empty()
        st.error(
            "❌ Gagal menghapus data dari Supabase.\n\n"
            f"**Detail error:** `{e}`\n\n"
            f"Berhasil menghapus {total_deleted} dari {total} baris sebelum gagal. "
            "Coba jalankan penghapusan ulang untuk melanjutkan sisa data, "
            "atau perkecil `batch_size` jika timeout terus terjadi.\n\n"
            "Jika error masih berupa `statement timeout`, pertimbangkan menaikkan "
            "batas waktu statement di Supabase:\n\n"
            "```sql\n"
            "ALTER ROLE anon SET statement_timeout = '60s';\n"
            "ALTER ROLE authenticated SET statement_timeout = '60s';\n"
            "```\n"
            "(Lalu restart koneksi/project agar setting baru berlaku.)"
        )
        raise

    progress.empty()
    return total_deleted


# =============================================================================
# UI: SIDEBAR NAVIGASI
# =============================================================================
st.sidebar.title("🗂️ Web Archive URL Analyzer")
st.sidebar.caption("Analisis & kelola URL hasil scraping Web Archive")

page = st.sidebar.radio(
    "Menu",
    [
        "📤 Upload & Simpan",
        "📊 Dashboard & Statistik",
        "🔍 Pencarian URL",
        "🗑️ Manajemen Data",
    ],
)

client = check_connection()

st.sidebar.divider()
if st.sidebar.button("🔄 Refresh data dari database"):
    load_all_data.clear()
    st.rerun()


# =============================================================================
# HALAMAN 1: UPLOAD & SIMPAN
# =============================================================================
if page == "📤 Upload & Simpan":
    st.title("📤 Upload & Simpan URL")
    st.write(
        "Unggah file `.txt` berisi daftar URL hasil scraping Web Archive "
        "(satu URL per baris). Aplikasi akan otomatis mengekstrak domain "
        "dan mengkategorikan ekstensi file."
    )

    uploaded_file = st.file_uploader("Pilih file .txt", type=["txt"])

    if uploaded_file is not None:
        content = uploaded_file.read().decode("utf-8", errors="ignore")
        df_parsed, invalid_count = parse_txt_content(content)

        col1, col2, col3 = st.columns(3)
        col1.metric("Total baris valid", len(df_parsed))
        col2.metric("Baris tidak valid dilewati", invalid_count)
        col3.metric("Domain unik", df_parsed["domain"].nunique() if not df_parsed.empty else 0)

        if df_parsed.empty:
            st.warning("Tidak ditemukan URL valid pada file ini.")
        else:
            st.subheader("Pratinjau Data")
            st.dataframe(df_parsed, use_container_width=True, height=300)

            st.subheader("Ringkasan Ekstensi (pada file ini)")
            ext_summary = df_parsed["extension"].value_counts().reset_index()
            ext_summary.columns = ["extension", "jumlah"]
            st.bar_chart(ext_summary.set_index("extension"))

            skip_duplicates = st.checkbox(
                "Lewati URL yang sudah ada di database (hindari duplikat)", value=True
            )

            if st.button("💾 Simpan ke Supabase", type="primary"):
                with st.spinner("Mengecek data & menyimpan..."):
                    existing_df = load_all_data(client) if skip_duplicates else None
                    inserted, after_dedupe = insert_urls(client, df_parsed, dedupe_against=existing_df)
                load_all_data.clear()
                skipped = len(df_parsed) - after_dedupe
                st.success(
                    f"Berhasil menyimpan **{inserted}** URL baru ke Supabase."
                    + (f" ({skipped} URL duplikat dilewati)" if skipped > 0 else "")
                )


# =============================================================================
# HALAMAN 2: DASHBOARD & STATISTIK
# =============================================================================
elif page == "📊 Dashboard & Statistik":
    st.title("📊 Dashboard & Statistik")

    with st.spinner("Memuat data dari Supabase..."):
        df = load_all_data(client)

    if df.empty:
        st.info("Belum ada data. Silakan upload file .txt terlebih dahulu.")
    else:
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Total URL", len(df))
        col2.metric("Total Domain", df["domain"].nunique())
        col3.metric(
            "URL dengan file dikenali",
            int((df["extension"] != "unknown").sum()),
        )
        col4.metric("URL kategori unknown", int((df["extension"] == "unknown").sum()))

        st.divider()

        c1, c2 = st.columns(2)

        with c1:
            st.subheader("Distribusi per Ekstensi")
            ext_counts = df["extension"].value_counts().reset_index()
            ext_counts.columns = ["extension", "jumlah"]
            st.bar_chart(ext_counts.set_index("extension"))
            st.dataframe(ext_counts, use_container_width=True, hide_index=True)

        with c2:
            st.subheader("Top 15 Domain berdasarkan Jumlah URL")
            domain_counts = (
                df.groupby("domain").size().reset_index(name="jumlah").sort_values("jumlah", ascending=False)
            )
            top_domains = domain_counts.head(15)
            st.bar_chart(top_domains.set_index("domain"))
            st.dataframe(domain_counts, use_container_width=True, hide_index=True, height=300)

        st.divider()
        st.subheader("Tabel Silang: Domain x Ekstensi")
        cross_tab = pd.crosstab(df["domain"], df["extension"])
        st.dataframe(cross_tab, use_container_width=True)


# =============================================================================
# HALAMAN 3: PENCARIAN URL
# =============================================================================
elif page == "🔍 Pencarian URL":
    st.title("🔍 Pencarian URL")

    with st.spinner("Memuat data dari Supabase..."):
        df = load_all_data(client)

    if df.empty:
        st.info("Belum ada data. Silakan upload file .txt terlebih dahulu.")
    else:
        col1, col2 = st.columns([2, 1])
        with col1:
            keyword = st.text_input("Cari berdasarkan URL atau kata kunci", "")
        with col2:
            ext_filter = st.multiselect(
                "Filter ekstensi",
                options=sorted(df["extension"].unique()),
            )

        domain_filter = st.multiselect(
            "Filter domain",
            options=sorted(df["domain"].unique()),
        )

        filtered = df.copy()

        if keyword:
            filtered = filtered[filtered["full_url"].str.contains(keyword, case=False, na=False)]

        if ext_filter:
            filtered = filtered[filtered["extension"].isin(ext_filter)]

        if domain_filter:
            filtered = filtered[filtered["domain"].isin(domain_filter)]

        st.write(f"Menampilkan **{len(filtered)}** dari {len(df)} URL")
        st.dataframe(
            filtered[["domain", "full_url", "extension", "created_at"]]
            if "created_at" in filtered.columns
            else filtered,
            use_container_width=True,
            height=450,
        )

        csv_data = filtered.to_csv(index=False).encode("utf-8")
        st.download_button(
            "⬇️ Unduh hasil sebagai CSV",
            data=csv_data,
            file_name=f"hasil_pencarian_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
            mime="text/csv",
        )


# =============================================================================
# HALAMAN 4: MANAJEMEN DATA
# =============================================================================
elif page == "🗑️ Manajemen Data":
    st.title("🗑️ Manajemen Data")
    st.write("Hapus seluruh data URL berdasarkan Nama Domain.")

    with st.spinner("Memuat data dari Supabase..."):
        df = load_all_data(client)

    if df.empty:
        st.info("Belum ada data untuk dikelola.")
    else:
        domain_counts = (
            df.groupby("domain").size().reset_index(name="jumlah_url").sort_values("jumlah_url", ascending=False)
        )
        st.dataframe(domain_counts, use_container_width=True, hide_index=True, height=300)

        st.divider()
        selected_domain = st.selectbox("Pilih domain yang akan dihapus", options=domain_counts["domain"])

        if selected_domain:
            jumlah = int(domain_counts.loc[domain_counts["domain"] == selected_domain, "jumlah_url"].iloc[0])
            st.warning(f"Anda akan menghapus **{jumlah} URL** dari domain **{selected_domain}**. Tindakan ini tidak dapat dibatalkan.")

            confirm = st.checkbox(f"Saya yakin ingin menghapus semua data domain '{selected_domain}'")

            if st.button("🗑️ Hapus Data", type="primary", disabled=not confirm):
                with st.spinner("Menghapus data..."):
                    deleted = delete_by_domain(client, selected_domain)
                load_all_data.clear()
                st.success(f"Berhasil menghapus {deleted} baris data untuk domain '{selected_domain}'.")
                st.rerun()
