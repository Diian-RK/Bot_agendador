import os
import sqlite3
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv
from cryptography.fernet import Fernet

env_path = Path(__file__).parent / ".env"
load_dotenv(dotenv_path=env_path)

DB_NAME = str(Path(__file__).parent / "scheduler.db")

ENCRYPTION_KEY = os.getenv("ENCRYPTION_KEY")
if not ENCRYPTION_KEY:
    raise RuntimeError("Erro de configuração: ENCRYPTION_KEY precisa estar definida no .env")

cipher = Fernet(ENCRYPTION_KEY.encode())


def criptografar(texto: str) -> str:
    return cipher.encrypt(texto.encode()).decode()


def descriptografar(token: str) -> str:
    return cipher.decrypt(token.encode()).decode()


def get_conn():
    conn = sqlite3.connect(DB_NAME, timeout=10)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with get_conn() as conn:
        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS usuarios (
                telegram_user_id INTEGER PRIMARY KEY,
                telefone TEXT NOT NULL,
                session_string TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agendamentos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_user_id INTEGER NOT NULL,
                destino_id INTEGER NOT NULL,
                destino_nome TEXT,
                mensagem TEXT NOT NULL,
                horario TEXT NOT NULL,
                frequencia TEXT NOT NULL,
                data_ref TEXT,
                ativo INTEGER DEFAULT 1,
                FOREIGN KEY (telegram_user_id) REFERENCES usuarios (telegram_user_id) ON DELETE CASCADE
            )
        """)

        conn.commit()


def salvar_usuario(telegram_user_id: int, telefone: str, session_string: str):
    sessao_cifrada = criptografar(session_string)
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO usuarios (telegram_user_id, telefone, session_string)
            VALUES (?, ?, ?)
            ON CONFLICT(telegram_user_id) DO UPDATE SET
                telefone = excluded.telefone,
                session_string = excluded.session_string
        """, (telegram_user_id, telefone, sessao_cifrada))
        conn.commit()


def buscar_usuario(telegram_user_id: int):
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT telefone, session_string FROM usuarios WHERE telegram_user_id = ?", (telegram_user_id,))
        row = cursor.fetchone()

    if not row:
        return None
    telefone, sessao_cifrada = row
    return (telefone, descriptografar(sessao_cifrada))


def remover_usuario(telegram_user_id: int):
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM agendamentos WHERE telegram_user_id = ?", (telegram_user_id,))
        cursor.execute("DELETE FROM usuarios WHERE telegram_user_id = ?", (telegram_user_id,))
        conn.commit()


def salvar_agendamento(telegram_user_id: int, destino_id: int, destino_nome: str, mensagem: str, horario: str, frequencia: str, data_ref: str = None):
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO agendamentos (telegram_user_id, destino_id, destino_nome, mensagem, horario, frequencia, data_ref)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (telegram_user_id, destino_id, destino_nome, mensagem, horario, frequencia, data_ref))
        conn.commit()


def contar_agendamentos_ativos(telegram_user_id: int) -> int:
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM agendamentos WHERE telegram_user_id = ? AND ativo = 1", (telegram_user_id,))
        return cursor.fetchone()[0]


def listar_agendamentos_usuario(telegram_user_id: int):
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, destino_nome, horario, frequencia, mensagem
            FROM agendamentos
            WHERE telegram_user_id = ? AND ativo = 1
            ORDER BY horario ASC
        """, (telegram_user_id,))
        return cursor.fetchall()


def cancelar_agendamento_usuario(agendamento_id: int, telegram_user_id: int) -> bool:
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE agendamentos
            SET ativo = 0
            WHERE id = ? AND telegram_user_id = ? AND ativo = 1
        """, (agendamento_id, telegram_user_id))
        alterados = cursor.rowcount
        conn.commit()
    return alterados > 0


def desativar_agendamento(agendamento_id: int):
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE agendamentos SET ativo = 0 WHERE id = ?", (agendamento_id,))
        conn.commit()


def buscar_agendamentos_para_disparo(horario_atual: str, hoje: datetime):
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT a.id, a.destino_id, a.mensagem, a.frequencia, a.data_ref, u.session_string
            FROM agendamentos a
            JOIN usuarios u ON a.telegram_user_id = u.telegram_user_id
            WHERE a.horario = ? AND a.ativo = 1
        """, (horario_atual,))
        rows = cursor.fetchall()

    validos = []
    for row in rows:
        ag_id, destino_id, mensagem, freq, data_ref, sessao_cifrada = row
        session_str = descriptografar(sessao_cifrada)

        if freq in ("diario", "uma_vez"):
            validos.append((ag_id, destino_id, mensagem, freq, session_str))
        elif data_ref:
            ref = datetime.strptime(data_ref, "%Y-%m-%d")
            if freq == "semanal" and hoje.weekday() == ref.weekday():
                validos.append((ag_id, destino_id, mensagem, freq, session_str))
            elif freq == "mensal" and hoje.day == ref.day:
                validos.append((ag_id, destino_id, mensagem, freq, session_str))
            elif freq == "anual" and (hoje.day, hoje.month) == (ref.day, ref.month):
                validos.append((ag_id, destino_id, mensagem, freq, session_str))
            elif freq == "data_especifica" and hoje.date() == ref.date():
                validos.append((ag_id, destino_id, mensagem, freq, session_str))

    return validos