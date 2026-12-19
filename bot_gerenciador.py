import os
import time
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from dotenv import load_dotenv


from telethon.errors import (
    SessionPasswordNeededError,
    FloodWaitError,
    AuthKeyUnregisteredError,
    ChatWriteForbiddenError,
)
from telethon import TelegramClient
from telethon.sessions import StringSession


from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

import database

env_path = Path(__file__).parent / ".env"
load_dotenv(dotenv_path=env_path)

API_ID_RAW = os.getenv("API_ID")
API_HASH = os.getenv("API_HASH")
BOT_TOKEN = os.getenv("BOT_TOKEN")

if not API_ID_RAW or not API_HASH or not BOT_TOKEN:
    raise RuntimeError("Erro de configuração: API_ID, API_HASH e BOT_TOKEN precisam estar definidos no .env")

API_ID = int(API_ID_RAW)
FUSO_BR = ZoneInfo("America/Sao_Paulo")
LIMITE_AGENDAMENTOS_FREE = 5
TIMEOUT_LOGIN_SEGUNDOS = 180

TELEFONE, CODIGO, SENHA_2FA = range(3)
ESCOLHER_CHAT, DIGITAR_MENSAGEM, DIGITAR_HORARIO, ESCOLHER_FREQUENCIA, DIGITAR_DATA = range(3, 8)

clientes_login = {}

NOMES_FREQUENCIA = {
    "diario": "Todos os dias",
    "semanal": "1x por semana",
    "mensal": "1x por mês",
    "anual": "1x por ano",
    "data_especifica": "Dia específico",
    "uma_vez": "Uma vez definitiva",
}


async def limpar_logins_expirados():
    agora = time.time()
    expirados = [
        uid for uid, dados in clientes_login.items()
        if agora - dados["criado_em"] > TIMEOUT_LOGIN_SEGUNDOS
    ]
    for uid in expirados:
        dados = clientes_login.pop(uid, None)
        if dados:
            try:
                await dados["client"].disconnect()
            except Exception:
                pass
            print(f"[Limpeza] Login abandonado pelo usuário {uid} desconectado.")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = (
        "Bem-vindo ao Agendador de Mensagens!\n\n"
        "Comandos disponíveis:\n"
        "1. /conectar - Vincular sua conta do Telegram\n"
        "2. /agendar - Agendar uma mensagem (até 5 ativas)\n"
        "3. /meus_agendamentos - Listar ou cancelar agendamentos ativos\n"
        "4. /status - Ver sua conta e cota usada\n"
        "5. /desconectar - Apagar sua sessão e dados do servidor\n"
        "6. /cancelar - Cancelar a operação atual\n\n"
        "Aviso: Sua sessão é armazenada com criptografia. Use apenas em grupos próprios ou contatos autorizados para evitar bloqueios anti-spam do Telegram."
    )
    await update.message.reply_text(texto)


async def status_conta(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    usuario = database.buscar_usuario(user_id)
    if not usuario:
        await update.message.reply_text("Você não possui conta conectada. Use /conectar para começar.")
        return

    telefone, _ = usuario
    ativos = database.contar_agendamentos_ativos(user_id)
    tel_mascarado = f"{telefone[:4]}*****{telefone[-2:]}" if len(telefone) >= 8 else "***"
    await update.message.reply_text(
        f"Conta conectada: {tel_mascarado}\n"
        f"Agendamentos ativos: {ativos}/{LIMITE_AGENDAMENTOS_FREE}\n\n"
        "Use /meus_agendamentos para cancelar um envio específico ou /desconectar para apagar tudo."
    )


async def meus_agendamentos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    lista = database.listar_agendamentos_usuario(user_id)

    if not lista:
        await update.message.reply_text("Você não possui nenhum agendamento ativo no momento.")
        return

    texto = "Seus agendamentos ativos (clique no botão para cancelar):\n\n"
    botoes = []
    for ag_id, destino, horario, freq, msg in lista:
        freq_nome = NOMES_FREQUENCIA.get(freq, freq)
        resumo_msg = (msg[:22] + "...") if len(msg) > 22 else msg
        texto += f"• #{ag_id} | {horario} ({freq_nome}) -> {destino}\n  \"{resumo_msg}\"\n\n"
        botoes.append([
            InlineKeyboardButton(f"❌ Cancelar #{ag_id} ({horario} - {destino[:15]})", callback_data=f"delag_{ag_id}")
        ])

    await update.message.reply_text(texto, reply_markup=InlineKeyboardMarkup(botoes))


async def callback_cancelar_agendamento(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id
    ag_id = int(query.data.replace("delag_", ""))

    if database.cancelar_agendamento_usuario(ag_id, user_id):
        await query.edit_message_text(f"Agendamento #{ag_id} cancelado com sucesso! Use /meus_agendamentos para ver os restantes.")
    else:
        await query.edit_message_text("Esse agendamento já foi cancelado ou não pertence a você.")


async def desconectar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    usuario = database.buscar_usuario(user_id)
    if not usuario:
        await update.message.reply_text("Nenhuma conta vinculada encontrada.")
        return

    _, session_str = usuario
    try:
        client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
        await client.connect()
        await client.log_out()
    except Exception:
        pass

    database.remover_usuario(user_id)
    await update.message.reply_text(
        "Sua sessão foi encerrada no Telegram e todos os seus dados e agendamentos foram apagados do servidor."
    )


# --- FLUXO 1: CONECTAR CONTA ---
async def iniciar_conexao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Digite o seu número de telefone com código do país e DDD.\n"
        "Exemplo: +5511999999999"
    )
    return TELEFONE


async def receber_telefone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    telefone = update.message.text.strip().replace(" ", "").replace("-", "")

    if not telefone.startswith("+") or len(telefone) < 10:
        await update.message.reply_text("O número precisa começar com + e DDD (ex: +5511999999999). Tente novamente:")
        return TELEFONE

    antigo = clientes_login.pop(user_id, None)
    if antigo:
        try:
            await antigo["client"].disconnect()
        except Exception:
            pass

    await update.message.reply_text("Enviando código de verificação para o seu Telegram...")

    client = TelegramClient(StringSession(), API_ID, API_HASH)
    await client.connect()

    try:
        sent = await client.send_code_request(telefone)
        clientes_login[user_id] = {
            "client": client,
            "telefone": telefone,
            "phone_code_hash": sent.phone_code_hash,
            "criado_em": time.time(),
        }
        await update.message.reply_text(
            "Código enviado! Olhe a mensagem oficial do Telegram.\n\n"
            "IMPORTANTE: Digite o código SEPARADO POR ESPAÇOS (ex: 1 2 3 4 5).\n"
            "Se mandar tudo junto, o Telegram bloqueia o login por segurança."
        )
        return CODIGO
    except Exception as e:
        await client.disconnect()
        await update.message.reply_text(f"Erro ao enviar código: {e}\nUse /conectar para tentar de novo.")
        return ConversationHandler.END


async def receber_codigo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    codigo = update.message.text.strip().replace(" ", "").replace("-", "")
    dados = clientes_login.get(user_id)

    if not dados:
        await update.message.reply_text("Sessão expirada. Digite /conectar novamente.")
        return ConversationHandler.END

    client = dados["client"]

    try:
        await client.sign_in(
            phone=dados["telefone"],
            code=codigo,
            phone_code_hash=dados["phone_code_hash"],
        )
    except SessionPasswordNeededError:
        await update.message.reply_text("Sua conta tem verificação em duas etapas (2FA). Digite sua senha:")
        return SENHA_2FA
    except Exception as e:
        await client.disconnect()
        clientes_login.pop(user_id, None)
        await update.message.reply_text(f"Código inválido ou erro: {e}\nUse /conectar para recomeçar.")
        return ConversationHandler.END

    session_str = client.session.save()
    database.salvar_usuario(user_id, dados["telefone"], session_str)
    await client.disconnect()
    clientes_login.pop(user_id, None)

    await update.message.reply_text("Conta conectada com sucesso (sessão criptografada)! Use /agendar para programar um envio.")
    return ConversationHandler.END


async def receber_senha_2fa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    senha = update.message.text.strip()
    dados = clientes_login.get(user_id)

    if not dados:
        await update.message.reply_text("Sessão expirada. Digite /conectar novamente.")
        return ConversationHandler.END

    client = dados["client"]

    try:
        await client.sign_in(password=senha)
        session_str = client.session.save()
        database.salvar_usuario(user_id, dados["telefone"], session_str)
        await client.disconnect()
        clientes_login.pop(user_id, None)

        await update.message.reply_text("Conta conectada com sucesso (sessão criptografada)! Use /agendar para programar um envio.")
    except Exception as e:
        await client.disconnect()
        clientes_login.pop(user_id, None)
        await update.message.reply_text(f"Senha incorreta ou erro: {e}\nUse /conectar para tentar novamente.")

    return ConversationHandler.END


# --- FLUXO 2: AGENDAR MENSAGEM ---
async def iniciar_agendamento(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    usuario = database.buscar_usuario(user_id)

    if not usuario:
        await update.message.reply_text("Você ainda não conectou sua conta. Use /conectar primeiro.")
        return ConversationHandler.END

    ativos = database.contar_agendamentos_ativos(user_id)
    if ativos >= LIMITE_AGENDAMENTOS_FREE:
        await update.message.reply_text(
            f"Você atingiu o limite de {LIMITE_AGENDAMENTOS_FREE} agendamentos ativos simultâneos.\n"
            "Use /meus_agendamentos para cancelar algum envio antigo antes de criar outro."
        )
        return ConversationHandler.END

    await update.message.reply_text("Buscando seus grupos e contatos recentes...")

    _, session_str = usuario
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    try:
        await client.connect()
        botoes = []
        mapa_chats = {}
        async for dialog in client.iter_dialogs(limit=15):
            nome = dialog.name or "Sem Nome"
            chat_id = str(dialog.id)
            mapa_chats[chat_id] = nome
            botoes.append([InlineKeyboardButton(nome[:35], callback_data=f"chat_{chat_id}")])
    except AuthKeyUnregisteredError:
        database.remover_usuario(user_id)
        await update.message.reply_text("Sua sessão foi encerrada no aparelho. Use /conectar novamente.")
        return ConversationHandler.END
    finally:
        await client.disconnect()

    context.user_data["mapa_chats"] = mapa_chats
    reply_markup = InlineKeyboardMarkup(botoes)
    await update.message.reply_text("Escolha o grupo ou contato de destino:", reply_markup=reply_markup)
    return ESCOLHER_CHAT


async def chat_escolhido(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    chat_id = int(query.data.replace("chat_", ""))
    nome_chat = context.user_data.get("mapa_chats", {}).get(str(chat_id), "Destino")

    context.user_data["destino_id"] = chat_id
    context.user_data["destino_nome"] = nome_chat

    await query.edit_message_text(f"Destino selecionado: {nome_chat}\n\nAgora digite a mensagem que deseja enviar:")
    return DIGITAR_MENSAGEM


async def receber_mensagem(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = update.message.text
    if len(texto) > 2000:
        await update.message.reply_text("Mensagem muito longa (máximo 2000 caracteres). Envie uma versão menor:")
        return DIGITAR_MENSAGEM

    context.user_data["mensagem"] = texto
    await update.message.reply_text(
        "Qual horário deve ser enviada? (Horário de Brasília)\n"
        "Digite no formato HH:MM (ex: 08:30 ou 21:15):"
    )
    return DIGITAR_HORARIO


async def receber_horario(update: Update, context: ContextTypes.DEFAULT_TYPE):
    horario = update.message.text.strip()

    try:
        datetime.strptime(horario, "%H:%M")
    except ValueError:
        await update.message.reply_text("Formato inválido! Digite exatamente como HH:MM (ex: 09:05):")
        return DIGITAR_HORARIO

    context.user_data["horario"] = horario

    botoes = [
        [InlineKeyboardButton("Todos os dias", callback_data="freq_diario")],
        [InlineKeyboardButton("Uma vez por semana", callback_data="freq_semanal")],
        [InlineKeyboardButton("Uma vez por mês", callback_data="freq_mensal")],
        [InlineKeyboardButton("Uma vez por ano", callback_data="freq_anual")],
        [InlineKeyboardButton("Apenas em um dia específico", callback_data="freq_data_especifica")],
        [InlineKeyboardButton("Uma vez definitiva (próximo horário)", callback_data="freq_uma_vez")],
    ]
    await update.message.reply_text(
        "Com qual frequência deseja enviar?",
        reply_markup=InlineKeyboardMarkup(botoes),
    )
    return ESCOLHER_FREQUENCIA


async def frequencia_escolhida(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    freq = query.data.replace("freq_", "")
    context.user_data["frequencia"] = freq

    if freq in ("diario", "uma_vez"):
        return await finalizar_agendamento(query, context, data_ref=None)

    instrucoes_data = {
        "semanal": "Digite uma data (DD/MM/AAAA) que caia no dia da semana desejado (ex: a data da próxima sexta-feira):",
        "mensal": "Digite uma data (DD/MM/AAAA) contendo o dia do mês desejado (ex: 15/12/2026 para todo dia 15):",
        "anual": "Digite a data anual desejada no formato DD/MM/AAAA (ex: 25/12/2026):",
        "data_especifica": "Digite a data exata do envio no formato DD/MM/AAAA (ex: 10/12/2026):",
    }
    await query.edit_message_text(instrucoes_data[freq])
    return DIGITAR_DATA


async def receber_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto_data = update.message.text.strip()

    try:
        dt = datetime.strptime(texto_data, "%d/%m/%Y")
        data_iso = dt.strftime("%Y-%m-%d")
    except ValueError:
        await update.message.reply_text("Data inválida! Digite no formato DD/MM/AAAA (ex: 15/12/2026):")
        return DIGITAR_DATA

    return await finalizar_agendamento(update, context, data_ref=data_iso, data_exibicao=texto_data)


async def finalizar_agendamento(alvo, context: ContextTypes.DEFAULT_TYPE, data_ref: str = None, data_exibicao: str = None):
    user_id = alvo.from_user.id if hasattr(alvo, "from_user") else alvo.effective_user.id
    destino_id = context.user_data["destino_id"]
    destino_nome = context.user_data["destino_nome"]
    mensagem = context.user_data["mensagem"]
    horario = context.user_data["horario"]
    freq = context.user_data["frequencia"]

    database.salvar_agendamento(user_id, destino_id, destino_nome, mensagem, horario, freq, data_ref)

    resumo = (
        f"Agendamento salvo com sucesso!\n\n"
        f"Destino: {destino_nome}\n"
        f"Horário: {horario} (Brasília)\n"
        f"Frequência: {NOMES_FREQUENCIA[freq]}\n"
    )
    if data_exibicao:
        resumo += f"Data base: {data_exibicao}\n"
    resumo += f"Mensagem: {mensagem}"

    if hasattr(alvo, "edit_message_text"):
        await alvo.edit_message_text(resumo)
    else:
        await alvo.message.reply_text(resumo)

    return ConversationHandler.END


async def cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    dados = clientes_login.pop(user_id, None)
    if dados:
        try:
            await dados["client"].disconnect()
        except Exception:
            pass
    await update.message.reply_text("Operação cancelada.")
    return ConversationHandler.END


# --- MOTOR DE DISPARO AUTOMÁTICO ---
async def verificar_e_disparar(application):
    await limpar_logins_expirados()

    agora_dt = datetime.now(FUSO_BR)
    horario_atual = agora_dt.strftime("%H:%M")
    tarefas = database.buscar_agendamentos_para_disparo(horario_atual, agora_dt)

    for tarefa in tarefas:
        ag_id, destino_id, mensagem, freq, session_str = tarefa
        client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
        try:
            await client.connect()
            try:
                await client.send_message(destino_id, mensagem)
            except ValueError:
                # Só busca diálogos se o Telethon não tiver a entidade em cache
                await client.get_dialogs(limit=20)
                await client.send_message(destino_id, mensagem)

            print(f"[{horario_atual}] Agendamento #{ag_id} ({freq}) enviado para {destino_id}")

            if freq in ("uma_vez", "data_especifica"):
                database.desativar_agendamento(ag_id)
                print(f"[{horario_atual}] Agendamento #{ag_id} encerrado automaticamente.")

            await asyncio.sleep(0.5)

        except ChatWriteForbiddenError:
            print(f"[{horario_atual}] Grupo fechado no agendamento #{ag_id} (destino {destino_id}).")
            if freq in ("uma_vez", "data_especifica"):
                database.desativar_agendamento(ag_id)
            # Se quiser notificar o usuário no privado, basta garantir que buscar_agendamentos_para_disparo retorne user_id
            # e chamar: await application.bot.send_message(chat_id=user_id, text="Não foi possível enviar: o grupo está fechado.")

        except FloodWaitError as e:
            print(f"[{horario_atual}] FloodWait no agendamento #{ag_id}: aguardar {e.seconds}s")
        except AuthKeyUnregisteredError:
            database.desativar_agendamento(ag_id)
            print(f"[{horario_atual}] Sessão revogada no agendamento #{ag_id}; desativado.")
        except Exception as e:
            print(f"[{horario_atual}] Erro no agendamento #{ag_id}: {e}")
        finally:
            await client.disconnect()


async def post_init(application):
    await application.bot.set_my_commands([
        BotCommand("start", "Iniciar e ver instruções"),
        BotCommand("conectar", "Vincular sua conta do Telegram"),
        BotCommand("agendar", "Programar uma nova mensagem"),
        BotCommand("meus_agendamentos", "Listar ou cancelar envios ativos"),
        BotCommand("status", "Ver conta vinculada e cota usada"),
        BotCommand("desconectar", "Apagar sessão e dados do servidor"),
        BotCommand("cancelar", "Cancelar a operação atual"),
    ])

    scheduler = AsyncIOScheduler(timezone=FUSO_BR)
    scheduler.add_job(
        verificar_e_disparar,
        "cron",
        second=0,
        args=[application],
        max_instances=1,
        coalesce=True,
        misfire_grace_time=30,
    )
    scheduler.start()
    print("Agendador (APScheduler) iniciado no horário de Brasília!")


if __name__ == "__main__":
    database.init_db()
    app = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).build()

    conv_conectar = ConversationHandler(
        entry_points=[CommandHandler("conectar", iniciar_conexao)],
        states={
            TELEFONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receber_telefone)],
            CODIGO: [MessageHandler(filters.TEXT & ~filters.COMMAND, receber_codigo)],
            SENHA_2FA: [MessageHandler(filters.TEXT & ~filters.COMMAND, receber_senha_2fa)],
        },
        fallbacks=[CommandHandler("cancelar", cancelar)],
    )

    conv_agendar = ConversationHandler(
        entry_points=[CommandHandler("agendar", iniciar_agendamento)],
        states={
            ESCOLHER_CHAT: [CallbackQueryHandler(chat_escolhido, pattern="^chat_")],
            DIGITAR_MENSAGEM: [MessageHandler(filters.TEXT & ~filters.COMMAND, receber_mensagem)],
            DIGITAR_HORARIO: [MessageHandler(filters.TEXT & ~filters.COMMAND, receber_horario)],
            ESCOLHER_FREQUENCIA: [CallbackQueryHandler(frequencia_escolhida, pattern="^freq_")],
            DIGITAR_DATA: [MessageHandler(filters.TEXT & ~filters.COMMAND, receber_data)],
        },
        fallbacks=[CommandHandler("cancelar", cancelar)],
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status_conta))
    app.add_handler(CommandHandler("meus_agendamentos", meus_agendamentos))
    app.add_handler(CommandHandler("desconectar", desconectar))
    app.add_handler(CallbackQueryHandler(callback_cancelar_agendamento, pattern="^delag_"))
    app.add_handler(conv_conectar)
    app.add_handler(conv_agendar)

    print("Bot Gerenciador rodando com blindagem...")
    app.run_polling()