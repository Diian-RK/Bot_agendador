# Agendador de Mensagens 24/7 para Telegram

Bot gerenciador multiusuário desenvolvido em Python que permite conectar contas pessoais do Telegram e agendar envios automáticos (únicos ou recorrentes) com precisão de fuso horário e criptografia em repouso.

## Arquitetura e Stack
- **Python 3.12**
- **Telethon (`StringSession`)**: Autenticação MTProto via número de telefone, código de verificação e suporte a 2FA.
- **python-telegram-bot**: Interface conversacional assíncrona com menus inline (`ConversationHandler` e `BotCommand`).
- **APScheduler**: Agendador assíncrono configurado no fuso horário `America/Sao_Paulo`.
- **SQLite + Cryptography (`Fernet` / AES-128)**: Persistência local com criptografia simétrica das sessões de usuário em repouso.
- **Infraestrutura**: Deploy contínuo via `systemd` em VM Linux (Ubuntu 24.04 LTS Minimal) na Google Cloud Platform.

## Segurança Implementada
- **Criptografia em repouso**: Nenhuma `StringSession` é armazenada em texto puro no banco de dados.
- **Isolamento de acesso (anti-IDOR)**: Usuários só visualizam e cancelam agendamentos vinculados ao próprio `telegram_user_id`.
- **Controle de recursos e anti-flood**: Limite de agendamentos ativos por usuário, expiração automática de sessões de login abandonadas e tratamento de `FloodWaitError` / `AuthKeyUnregisteredError`.
- **Revogação total**: O comando `/desconectar` encerra a sessão ativa nos servidores do Telegram (`log_out`) e remove todos os registros do usuário do banco.

## Como Executar Localmente
1. Clone o repositório e instale as dependências:
   ```bash
   pip install -r requirements.txt
