# Monitor de Palavras-Chave no Telegram (macOS e SMTP)

Automação em Python + **Telethon** que monitora em tempo real grupos e canais do Telegram em que você participa e dispara **notificações nativas clicáveis no macOS** (direcionando diretamente para a mensagem no aplicativo do Telegram) e, opcionalmente, **alertas por e-mail via SMTP**.

> Tudo roda usando sua própria conta do Telegram (API MTProto oficial), sem passar mensagens por servidores de terceiros.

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

Edite o `.env` preenchendo:
- `TELEGRAM_API_ID` e `TELEGRAM_API_HASH` (e opcionalmente `TELEGRAM_PHONE`, ex: `+5511999999999`).
- Opcionalmente, caso queira receber alertas por e-mail, preencha também as variáveis `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM` e `SMTP_TO` (veja os detalhes na [Seção 6](#6-configurar-notificações-por-e-mail-smtp)).

> **Importante (`config.json` vs `.env`)**: alterações no `config.json` são recarregadas **automaticamente** em tempo real sem reiniciar o monitor; já alterações no `.env` exigem **reiniciar o serviço em segundo plano** (`./scripts/install_launchagent.sh` ou `launchctl kickstart -k "gui/$(id -u)/com.local.telegram-keyword-alerts"`).

---

## 3. Configurar palavras-chave e filtros (`config.json`)

Edite `config.json` para definir o que monitorar. O serviço **recarrega automaticamente** o `config.json` sempre que você salvar o arquivo — **não precisa reiniciar** o monitor em segundo plano.

Principais opções:
- `keywords`: lista de palavras ou frases (ex: `["promocao", "macbook"]`).
- `regex_keywords`: expressões regulares avançadas (opcional).
- `case_sensitive`: `false` ignora maiúsculas/minúsculas.
- `ignore_accents`: `true` faz `"promocao"` casar também com `"Promoção"`.
- `whole_word`: `true` evita casar partes de outra palavra.
- `include_public_groups` / `include_public_channels`: monitoram grupos públicos (supergrupos) e canais públicos.
- `include_private_groups` / `include_private_channels`: monitoram grupos privados e canais privados em que você participa.
- `ignore_own_messages`: `true` ignora mensagens enviadas por você mesmo.
- `ignored_chats` / `allowed_chats`: lista opcional de `@username`, título ou ID para ignorar ou restringir chats específicos.
- `sound`: nome do som do macOS (ex: `"Glass"`, `"Ping"`, `"Submarine"`, ou `""` para silencioso).
- `cooldown_seconds`: intervalo mínimo em segundos entre alertas da mesma palavra no mesmo chat (`0` avisa todas).
- `email`: bloco de configuração SMTP (desativado por padrão com `"enabled": false`; veja a [Seção 6](#6-configurar-notificações-por-e-mail-smtp)).

---

## 4. Fazer login uma única vez no Telegram

Execute no terminal:

```bash
./.venv/bin/python monitor.py --login
```

Informe o código enviado ao seu Telegram (e a senha 2FA, se tiver). Isso cria a sessão local `telegram_alerts.session` com permissão `600`.

---

## 5. Notificações clicáveis no macOS e permissões

### Instalar `terminal-notifier` (para clique direto na mensagem)

Para que clicar no banner da notificação abra diretamente a mensagem correspondente no aplicativo **Telegram** (`tg://resolve?...` ou `tg://privatepost?...`), instale o utilitário `terminal-notifier` via Homebrew:

```bash
brew install terminal-notifier
```

Como funciona:
- **Com `terminal-notifier` instalado**: clicar na notificação abre a mensagem exata no Telegram quando o chat suporta link direto (supergrupos e canais públicos ou privados). Em grupos básicos legados ou mensagens diretas sem suporte a deep link, a notificação é exibida normalmente sem erro.
- **Sem `terminal-notifier` (fallback)**: o monitor usa `/usr/bin/osascript` automaticamente, exibindo banner + som normalmente, porém sem ação de clique para abrir o Telegram.

### Permissões na Central de Notificações do macOS

Caso os banners não apareçam durante os testes:

1. Abra **Ajustes do Sistema → Notificações**.
2. Se estiver usando o `terminal-notifier`: localize **`terminal-notifier`** na lista de aplicativos, ative **Permitir notificações** e escolha o estilo **Banners** ou **Alertas** (dica: após rodar `--test-notification` uma primeira vez, o app passa a aparecer na lista).
3. Se estiver usando o fallback padrão do macOS: localize **Editor de Scripts** (*Script Editor*) e ative **Permitir notificações**.

### Testar grupos detectados e notificação no macOS

Listar os grupos e canais detectados na sua conta:

```bash
./.venv/bin/python monitor.py --list-groups
```

Testar a notificação nativa do macOS (com ação de clique para abrir o Telegram quando `terminal-notifier` estiver instalado):

```bash
./.venv/bin/python monitor.py --test-notification
```

---

## 6. Configurar notificações por e-mail (SMTP)

O suporte a e-mail funciona **em conjunto** com as notificações do macOS (quando ambos estão ativos) e envia mensagens com assunto, remetente, trecho encontrado e links clicáveis (`https://t.me/...` e `tg://...`). Caso ocorra algum erro de rede ou autenticação SMTP, a falha é registrada no log sem interromper o monitor nem impedir a notificação no macOS.

### Passo 1: Definir onde colocar os dados

- **Credenciais e segredos (recomendado no `.env`)**: `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM` e `SMTP_TO`.
- **Ativação e preferências (no `config.json`)**: bloco `"email"`. Campos preenchidos no `config.json` têm prioridade sobre o `.env`; campos vazios (`""`, `[]`) ou `null` usam automaticamente os valores do `.env`. A senha é sempre lida da variável de ambiente indicada em `password_env` (padrão `"SMTP_PASSWORD"`).

Exemplo para ativar no `config.json` usando os dados do `.env`:

```json
  "email": {
    "enabled": true,
    "smtp_host": "",
    "smtp_port": null,
    "security": null,
    "username": "",
    "password_env": "SMTP_PASSWORD",
    "from_email": "",
    "to_emails": [],
    "subject_prefix": "[Telegram Alerta]",
    "timeout_seconds": 15
  }
```

### Passo 2: Parâmetros por provedor

#### Gmail (usando Senha de App)
O Gmail não aceita a senha normal da conta via SMTP quando há verificação em duas etapas — é necessário gerar uma **Senha de App**:
1. Ative a **Verificação em duas etapas** em [myaccount.google.com/security](https://myaccount.google.com/security).
2. Acesse **Senhas de app** (*App passwords*), crie uma nova senha (ex: `Telegram Alerts`) e copie os 16 caracteres gerados (sem espaços).
3. Configure no `.env`:
   ```env
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_SECURITY=starttls
   SMTP_USERNAME=seuemail@gmail.com
   SMTP_PASSWORD=sua_senha_de_app_de_16_caracteres
   SMTP_FROM=seuemail@gmail.com
   SMTP_TO=destino@exemplo.com
   ```
   *(Alternativa com SSL direto: `SMTP_PORT=465` e `SMTP_SECURITY=ssl`.)*

#### Outlook / Hotmail / Microsoft 365
1. Para contas pessoais (`@outlook.com`, `@hotmail.com`, `@live.com`), use `smtp-mail.outlook.com`; para contas corporativas Microsoft 365, use `smtp.office365.com` (com **SMTP AUTH** habilitado pelo administrador e Senha de App caso use 2FA).
2. Configure no `.env`:
   ```env
   SMTP_HOST=smtp-mail.outlook.com
   SMTP_PORT=587
   SMTP_SECURITY=starttls
   SMTP_USERNAME=seuemail@outlook.com
   SMTP_PASSWORD=sua_senha_ou_senha_de_app
   SMTP_FROM=seuemail@outlook.com
   SMTP_TO=destino@exemplo.com
   ```

#### iCloud Mail
1. Com a autenticação de dois fatores ativada no ID Apple, acesse [appleid.apple.com](https://appleid.apple.com) → **Início de Sessão e Segurança** → **Senhas específicas de app** e gere uma senha para o monitor.
2. Configure no `.env` (use seu endereço completo `@icloud.com` / `@me.com` em `SMTP_USERNAME`):
   ```env
   SMTP_HOST=smtp.mail.me.com
   SMTP_PORT=587
   SMTP_SECURITY=starttls
   SMTP_USERNAME=seuemail@icloud.com
   SMTP_PASSWORD=sua_senha_especifica_de_app
   SMTP_FROM=seuemail@icloud.com
   SMTP_TO=destino@exemplo.com
   ```

#### Servidor SMTP próprio / customizado
Informe o endereço, a porta e o modo de segurança aceitos pelo seu provedor (`starttls`, `ssl` ou `none`):
```env
SMTP_HOST=smtp.seudominio.com
SMTP_PORT=587
SMTP_SECURITY=starttls
SMTP_USERNAME=usuario_smtp
SMTP_PASSWORD=senha_smtp
SMTP_FROM=alertas@seudominio.com
SMTP_TO=destino1@exemplo.com,destino2@exemplo.com
```

### Passo 3: Testar o envio e aplicar no serviço

Teste o envio de e-mail diretamente pela linha de comando (funciona mesmo com `"enabled": false` no `config.json`, desde que o SMTP esteja configurado):

```bash
./.venv/bin/python monitor.py --test-email
```

Depois de validar o teste, defina `"enabled": true` em `"email"` no `config.json`.
- Se você editou **apenas o `config.json`**, o monitor já recarrega sozinho.
- Se você editou o **`.env`**, reinicie o LaunchAgent para carregar as novas variáveis:
  ```bash
  ./scripts/install_launchagent.sh
  ```

---

## 7. Ativar em segundo plano no macOS (ao ligar o Mac)

Para instalar/atualizar e iniciar o serviço `launchd` (`com.local.telegram-keyword-alerts`) — já incluindo `/opt/homebrew/bin` e `/usr/local/bin` no `PATH` do serviço para localizar o `terminal-notifier`:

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

---

## 8. Executar online 24/7 sem manter o Mac ligado

**Sim, é totalmente possível.** Como o `monitor.py` se conecta diretamente aos servidores do Telegram via **Telethon** (protocolo MTProto sobre TCP/Internet) e usa apenas Python + `python-dotenv`, ele não depende da interface gráfica do macOS para monitorar mensagens nem para enviar e-mails via SMTP.

### O que é necessário levar para o servidor

1. **Ambiente Python**: Python 3.11+ com as dependências de `requirements.txt` (`telethon`, `python-dotenv`).
2. **Arquivos de configuração e sessão**:
   - `monitor.py` e `config.json` (com `"email": { "enabled": true, ... }`);
   - `.env` (com `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` e credenciais `SMTP_*`, com `chmod 600`);
   - `telegram_alerts.session` (`chmod 600`, **nunca** envie para repositórios Git).

### Atenção crítica: conflito de sessão (`AuthKeyDuplicatedError`)

**Nunca execute a mesma `telegram_alerts.session` simultaneamente no Mac e em um servidor na nuvem.** O protocolo MTProto do Telegram detecta duas conexões simultâneas usando a mesma chave de sessão e invalida a sessão (`AuthKeyDuplicatedError`).

Escolha uma das duas opções:
- **Mover a sessão do Mac para o servidor**: primeiro pare e remova o serviço no Mac (`./scripts/uninstall_launchagent.sh`) e só então copie `telegram_alerts.session` e `.env` via `scp` para o servidor.
- **Criar uma sessão separada no servidor**: mantenha o Mac desligado/independente ou faça `--login` diretamente no servidor gerando um novo arquivo de sessão dedicado a ele.

### Comportamento em servidor Linux / sem tela (headless)

- Em Linux/Docker (`sys.platform != "darwin"`), `terminal-notifier`, `/usr/bin/osascript` e o `LaunchAgent` (`Aqua`) não existem — o `monitor.py` detecta que não está no macOS e pula as notificações locais silenciosamente, sem gerar erros.
- Nesse cenário, o **e-mail SMTP (`"email.enabled": true`)** passa a ser o canal principal de alerta, entregando os detalhes da mensagem e links clicáveis (`https://t.me/...`) diretamente no aplicativo de e-mail do seu iPhone, Mac ou navegador.

### Opções viáveis de hospedagem vs. limitações

- **Recomendado (conexão contínua)**:
  - **VPS / VM na nuvem** (ex: Oracle Cloud Free Tier, Hetzner, DigitalOcean, AWS EC2) rodando Linux e gerenciada com **`systemd`** (`Restart=always`) para reiniciar automaticamente em quedas ou reboots.
  - **Container Docker** sempre ativo (`restart: unless-stopped`) em uma VM ou servidor próprio.
  - **Servidor doméstico / Raspberry Pi** ligado na tomada e na rede.
- **Não indicado (Serverless)**:
  - Funções efêmeras como AWS Lambda, Google Cloud Functions ou Vercel Functions **não servem** para este monitor, porque o Telethon precisa manter uma conexão TCP/MTProto persistente aberta em tempo real (`client.run_until_disconnected()`).
