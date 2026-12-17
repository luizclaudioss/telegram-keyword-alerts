# Monitor de Palavras-Chave no Telegram (macOS)

Automação local em Python + **Telethon** que monitora em tempo real os **grupos públicos** em que você participa no Telegram e dispara **notificações nativas do macOS** (banner + som) sempre que uma palavra-chave configurada aparecer.

> Tudo roda localmente no seu Mac usando sua própria conta do Telegram (API MTProto oficial), sem passar mensagens por servidores de terceiros.

---

## 1. Obter `API_ID` e `API_HASH` do Telegram

1. Acesse [https://my.telegram.org](https://my.telegram.org) e faça login com seu número do Telegram.
2. Clique em **API development tools**.
3. Crie um app (pode colocar qualquer nome/descrição, ex: `Mac Keyword Alerts` / plataforma `Desktop`).
4. Copie os valores de **`App api_id`** e **`App api_hash`**.

---

## 2. Configurar credenciais (`.env`)

No diretório do projeto (`/Users/luirdi/Github/telegram-keyword-alerts`):

```bash
cp .env.example .env
chmod 600 .env
```

Edite o `.env` preenchendo `TELEGRAM_API_ID` e `TELEGRAM_API_HASH` (e opcionalmente `TELEGRAM_PHONE`, ex: `+5511999999999`).

---

## 3. Configurar palavras-chave (`config.json`)

Edite `config.json` para definir o que monitorar. O serviço **recarrega automaticamente** o `config.json` sempre que você salvar o arquivo — **não precisa reiniciar** o monitor em segundo plano.

Principais opções:
- `keywords`: lista de palavras ou frases (ex: `["promocao", "macbook"]`).
- `regex_keywords`: expressões regulares avançadas (opcional).
- `case_sensitive`: `false` ignora maiúsculas/minúsculas.
- `ignore_accents`: `true` faz `"promocao"` casar também com `"Promoção"`.
- `whole_word`: `true` evita casar partes de outra palavra.
- `include_public_groups`: `true` monitora todos os grupos públicos em que você participa.
- `include_public_channels`: mude para `true` se também quiser monitorar canais públicos (broadcast).
- `ignored_chats` / `allowed_chats`: lista opcional de `@username`, título ou ID para ignorar ou restringir grupos específicos.
- `sound`: nome do som do macOS (ex: `"Glass"`, `"Ping"`, `"Submarine"`, ou `""` para silencioso).
- `cooldown_seconds`: intervalo mínimo em segundos entre alertas da mesma palavra no mesmo grupo (`0` avisa todas).

---

## 4. Fazer login uma única vez no Telegram

Execute no terminal:

```bash
./.venv/bin/python monitor.py --login
```

Informe o código enviado ao seu Telegram (e a senha 2FA, se tiver). Isso cria a sessão local `telegram_alerts.session` com permissão `600`.

---

## 5. Verificar grupos públicos e testar notificação

Listar os grupos públicos detectados na sua conta:

```bash
./.venv/bin/python monitor.py --list-groups
```

Testar a notificação nativa do macOS:

```bash
./.venv/bin/python monitor.py --test-notification
```

> **Dica de permissão no macOS**: caso o banner não apareça no teste, abra **Ajustes do Sistema → Notificações**, procure **Editor de Scripts** (*Script Editor*) e ative **Permitir notificações**.

---

## 6. Ativar em segundo plano (ao ligar o Mac)

Para instalar e iniciar o serviço `launchd` (`com.local.telegram-keyword-alerts`):

```bash
./scripts/install_launchagent.sh
```

Comandos úteis:
- Verificar status e últimos logs/alertas:
  ```bash
  ./scripts/status_launchagent.sh
  ```
- Desativar e remover o serviço em segundo plano:
  ```bash
  ./scripts/uninstall_launchagent.sh
  ```
- Histórico completo de alertas disparados: `logs/alerts.log`.
