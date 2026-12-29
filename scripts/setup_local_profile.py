"""
scripts/setup_local_profile.py — Setup ÚNICO do perfil Chrome dedicado e logado.

Abre um Chrome COMUM (não controlado por automação) sobre o perfil dedicado do
projeto (``data/chrome_profile/`` — o MESMO usado pela coleta), já na Shopee,
para você fazer login UMA vez.

Por que um Chrome comum (e não Playwright)
------------------------------------------
No login, NENHUM cliente de automação está conectado — a página vê um browser
100% humano (sem ``navigator.webdriver``, sem flags de automação). Por isso o
login pelo **Google** funciona aqui (num browser automatizado o Google recusa
com "este navegador pode não ser seguro"). O login fica salvo no perfil
dedicado e a coleta ataca esse mesmo Chrome via CDP.

O que precisa (e o que NÃO precisa) de login
--------------------------------------------
  * **Shopee** — PRECISA de login (a API v4 responde 403 sem conta). Pode ser
    via Google (funciona neste Chrome comum) ou e-mail/telefone.
  * **Mercado Livre** — não precisa no dia a dia, MAS logar é o antídoto do
    "login gate"/device-verification quando ele começa a pegar keyword atrás de
    keyword (incidente de 31/07/2026). Sessão logada não recebe o desafio.
  * **Magalu** — passou a interpor uma tela de identificação na busca
    (Ago/2026): a SERP volta como página de login e a coleta fecha em 0
    produtos. Logar no perfil é o antídoto. O ``--check`` daqui confere
    abrindo a própria busca, não um cookie.
  * **Casas Bahia** — não precisa de conta. Depende só de IP residencial +
    Chrome real, que este modo já entrega.

USO:
    python scripts/setup_local_profile.py                      # Shopee (padrão)
    python scripts/setup_local_profile.py --site mercadolivre  # login no ML (Chrome SEM debug)
    python scripts/setup_local_profile.py --site magalu        # login na Magalu
    python scripts/setup_local_profile.py --site ambos         # Shopee + ML
    python scripts/setup_local_profile.py --site todos         # + Magalu
    python scripts/setup_local_profile.py --check              # só relata status
    python scripts/setup_local_profile.py --no-login           # só abre o Chrome

    # atalho: preenche o formulário do ML com ML_EMAIL/ML_PASSWORD do .env
    # (2FA e verificação de dispositivo você conclui na janela do Chrome)
    python scripts/setup_local_profile.py --site mercadolivre --auto

Mercado Livre: login SEM porta de debug (Nov/2026)
--------------------------------------------------
O login do ML não conclui com o Chrome exposto em ``--remote-debugging-port``
(fica preso em ``/login/identification?challenge_id=...``). Para o ML o setup
fecha o Chrome de debug do perfil, abre o MESMO perfil sem a porta, espera
você logar e FECHAR a janela (é aí que os cookies vão para o disco), reabre
com a porta e confere abrindo a lista de Mais Vendidos — nas mesmas condições
da coleta. ``--com-debug`` volta ao comportamento antigo.

Depois de logar, rode a coleta:
    RAC_LOCAL_CHROME=1 python main.py --platforms ml magalu shopee casasbahia --pages 1
    (no Windows: scripts\\collect_local_authenticated.bat)
"""

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# rebrowser runtime fix precisa ser setado antes do import (igual à coleta).
os.environ.setdefault("REBROWSER_PATCHES_RUNTIME_FIX_MODE", "addBinding")

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

# --auto lê ML_EMAIL/ML_PASSWORD do .env (nunca do repositório).
try:  # dotenv é opcional — sem ele, --auto só funciona com env já exportada
    from dotenv import load_dotenv

    load_dotenv(_REPO_ROOT / ".env")
except Exception:
    pass

from scrapers.local_browser import (  # noqa: E402
    cdp_command_line,
    cdp_endpoint_if_up,
    close_chrome_via_cdp,
    find_chrome_exe,
    spawn_chrome,
    _import_sync_playwright,
    _resolve_port,
    _resolve_profile_dir,
)
from utils.ml_login import (  # noqa: E402
    DESAFIO,
    ERRO,
    FORM_AUSENTE,
    ML_EMAIL_FIELD,
    ML_LOGIN_LINK_SELECTORS,
    abrir_login_ml,
    fazer_login_ml,
    tem_campo_email,
)

_SHOPEE_HOME = "https://shopee.com.br/"

# Abrimos a HOME, não uma rota de login hardcoded: o ML troca o caminho do
# fluxo de login (`/jms/mlb/lgz/msl/login` virou 404 "Parece que esta página no
# existe" em 31/07/2026) e uma URL morta trava o setup inteiro. A home sempre
# existe e o botão "Entre" leva ao fluxo VIGENTE.
_ML_HOME = "https://www.mercadolivre.com.br/"

# Conferência funcional do ML: a MESMA página que a coleta de Mais Vendidos
# abre. Cookie de login no perfil não prova nada — em 10/11/2026 o perfil tinha
# 40 cookies, "sessão AUTENTICADA", e a lista caía no gate.
_ML_CHECK_URL = "https://www.mercadolivre.com.br/mais-vendidos/MLB1646"

# Magalu: home pra logar, busca pra CONFERIR que a SERP abre sem o muro de
# identificação que derrubou a coleta em Ago/2026.
_MAGALU_HOME = "https://www.magazineluiza.com.br/"
_MAGALU_SEARCH_URL = "https://www.magazineluiza.com.br/busca/ar+condicionado/"

# Sites suportados. `login_cookies` = any-of que indica sessão autenticada.
SITES = {
    "shopee": {
        "label":         "Shopee",
        "start_url":     _SHOPEE_HOME,
        "cookie_url":    "https://shopee.com.br",
        # csrftoken/SPC_SI saem até para visitante anônimo — sem ESTES a API
        # de busca responde 403.
        "login_cookies": ("SPC_EC", "SPC_ST", "SPC_U"),
        "obrigatorio":   True,
        "instrucoes": [
            "Na janela do Chrome que abriu, faça LOGIN na Shopee.",
            "Pode ser 'Continuar com o Google' (funciona neste Chrome comum)",
            "ou e-mail/telefone + senha.",
        ],
    },
    "mercadolivre": {
        "label":         "Mercado Livre",
        "start_url":     _ML_HOME,
        "cookie_url":    "https://www.mercadolivre.com.br",
        "login_cookies": ("orguseridp", "MELI_SESSION", "c_user_id"),
        # O ML coleta anônimo na maioria dos dias; logar é o antídoto quando o
        # device-verification (o "login gate") começa a pegar todas as keywords.
        "obrigatorio":   False,
        # O login do ML não conclui com a porta de debug aberta (Nov/2026):
        # loga num Chrome SEM debug e só depois reabre com a porta.
        "login_sem_debug": True,
        "instrucoes": [
            "Abriu a HOME do Mercado Livre (Chrome SEM porta de debug): clique em",
            "'Entre' (canto superior direito) e faça login com a SUA conta.",
            "Se pedir verificação de dispositivo, confirme no app ou no e-mail —",
            "é justamente esse desafio que derruba a coleta quando não está logado.",
            "Depois de logar, abra mercadolivre.com.br/mais-vendidos/MLB1646 na mão:",
            "se os produtos aparecerem ali, a coleta também vai passar.",
        ],
    },
    "magalu": {
        "label":         "Magalu",
        "start_url":     _MAGALU_HOME,
        "cookie_url":    "https://www.magazineluiza.com.br",
        # A Magalu não expõe um cookie de sessão com nome estável, então a
        # verificação aqui é FUNCIONAL: abrimos a SERP e olhamos se vieram
        # cards de produto ou a tela de identificação. É exatamente a
        # pergunta que importa pra coleta.
        "login_cookies": (),
        "check":         "serp",
        # Historicamente a Magalu coletava anônima; passou a interpor o muro
        # de login em sessões que considera suspeitas (Ago/2026).
        "obrigatorio":   False,
        "instrucoes": [
            "Abriu a HOME da Magalu: clique em 'Entre ou cadastre-se' e faça",
            "login com a SUA conta (e-mail/CPF + senha).",
            "Depois de logar, abra www.magazineluiza.com.br/busca/ar+condicionado/",
            "na mão: se os produtos aparecerem ali, a coleta também passa.",
        ],
    },
}


def _wait_cdp(port: int, seconds: int = 15) -> bool:
    """Espera (até `seconds`) o Chrome expor a porta de debug. True se subiu."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if cdp_endpoint_if_up(port) is not None:
            return True
        time.sleep(0.5)
    return cdp_endpoint_if_up(port) is not None


# O fluxo de login mora em utils/ml_login.py (Nov/2026) — o scraper do ML usa
# o mesmo código para relogar sozinho quando a sessão do perfil expira.
_ML_EMAIL_FIELD = ML_EMAIL_FIELD
_ML_LOGIN_LINK_SELECTORS = ML_LOGIN_LINK_SELECTORS
_tem_campo_email = tem_campo_email
_abrir_login_ml = abrir_login_ml


def _ml_auto_login(port: int) -> bool:
    """
    Preenche e-mail/senha do ML a partir do `.env` (ML_EMAIL / ML_PASSWORD).

    É um ATALHO, não o caminho padrão: quem digita é o CDP, e a tela de login do
    ML é justamente a mais vigiada do site. Se a conta tiver 2FA ou o ML pedir
    verificação de dispositivo, o script para e VOCÊ termina na janela do Chrome
    que já está aberta — o resultado (cookies no perfil) é o mesmo.

    Returns:
        True se chegou a enviar as credenciais; False se faltou dado ou o DOM
        não bateu (aí é login manual).
    """
    email = os.getenv("ML_EMAIL", "").strip()
    senha = os.getenv("ML_PASSWORD", "").strip()
    if not email or not senha:
        print(
            "\n  [--auto] ML_EMAIL / ML_PASSWORD não estão no .env — "
            "seguindo com login manual na janela do Chrome."
        )
        return False

    endpoint = cdp_endpoint_if_up(port)
    sync_playwright, _ = _import_sync_playwright()
    if endpoint is None or sync_playwright is None:
        print("  [--auto] Chrome/Playwright indisponível — login manual.")
        return False

    pw = None
    browser = None
    try:
        pw = sync_playwright().start()
        browser = pw.chromium.connect_over_cdp(endpoint, timeout=15_000)
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        page = ctx.new_page()
        resultado = fazer_login_ml(page, email, senha)
        if resultado == FORM_AUSENTE:
            print(
                "  [--auto] Não achei o formulário de login. Clique em 'Entre' "
                "na janela do Chrome e faça manualmente."
            )
            return False
        if resultado == DESAFIO:
            print(
                "  [--auto] O ML não concluiu o login sozinho (código/2FA, "
                "verificação de dispositivo ou credencial recusada). "
                f"Termine na janela do Chrome. Página atual: {page.url[:90]}"
            )
            return False
        if resultado == ERRO:
            print(
                "  [--auto] Não consegui preencher o formulário. "
                "Faça o login manualmente na janela do Chrome."
            )
            return False

        print(f"  [--auto] Credenciais enviadas. Página atual: {page.url[:90]}")
        print(
            "  [--auto] Se o ML pediu código/2FA ou verificação de dispositivo, "
            "conclua na janela do Chrome antes de dar ENTER."
        )
        return True
    except Exception as exc:
        print(
            f"  [--auto] Não consegui preencher o formulário ({exc}). "
            "Faça o login manualmente na janela do Chrome."
        )
        return False
    finally:
        _release_cdp(pw, browser)


def _release_cdp(pw, browser) -> None:
    """
    Solta a conexão CDP SEM fechar o Chrome do usuário.

    `browser.close()` numa conexão `connect_over_cdp` é ambíguo (a versão do
    Playwright decide se apenas desconecta ou se manda `Browser.close`) — e
    quando manda, a janela some no meio do login. Parar só o driver encerra o
    websocket e deixa o Chrome vivo, que é o modelo do perfil quente.

    Args:
        pw:      handle do sync_playwright a parar.
        browser: conexão CDP — recebida de propósito e deixada ABERTA; é o
                 Chrome do usuário, quem o fecha é o usuário.
    """
    try:
        if pw is not None:
            pw.stop()
    except Exception:
        pass


def _safe_content(page) -> str:
    """
    `page.content()` com uma segunda chance.

    O rebrowser-playwright às vezes perde o execution context durante uma
    navegação ("Cannot find context with specified id") — a página está
    saudável, o evaluate é que pegou o momento errado. Uma pausa curta e
    nova tentativa evita concluir o diagnóstico em cima de um HTML parcial.

    Devolve "" (em vez de propagar) na segunda falha: quem chama precisa
    distinguir "não consegui LER a página" de "a página não abriu" — são
    diagnósticos diferentes. Mesmo contrato do `MagaluScraper._safe_content`.
    """
    for tentativa in (1, 2):
        try:
            return page.content()
        except Exception as exc:
            if tentativa == 2:
                print(f"  [aviso] não consegui ler o HTML da página: {exc}")
            else:
                time.sleep(2)
    return ""


def _dump_check_html(html: str) -> str:
    """Salva o HTML da checagem em logs/ e devolve o caminho (ou "")."""
    try:
        log_dir = _REPO_ROOT / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / f"magalu_check_{time.strftime('%Y%m%d_%H%M%S')}.html"
        path.write_text(html[:200_000], encoding="utf-8")
        return str(path)
    except Exception:
        return ""


def _check_magalu_serp(ctx) -> bool:
    """
    Checagem funcional da Magalu: a busca abre ou cai no muro de login?

    Vale mais que olhar cookie: é literalmente a requisição que a coleta faz.
    Reusa os detectores do scraper pra não divergirem com o tempo.

    Distingue os três desfechos que exigem ações diferentes:
      * SERP renderizou           → coleta passa, nada a fazer
      * redirect pra tela de login → precisa logar no perfil
      * modal de identificação     → a coleta dispensa sozinha (ESC/fechar)

    Args:
        ctx: BrowserContext já conectado ao Chrome do perfil.

    Returns:
        True se a busca entrega produtos (com ou sem dispensar modal).
    """
    from scrapers.magalu import MagaluScraper

    page = None
    try:
        page = ctx.new_page()
        page.goto(_MAGALU_SEARCH_URL, wait_until="domcontentloaded", timeout=40_000)
        # A SERP hidrata client-side: esperar o card evita concluir "sem
        # produtos" só porque a página ainda estava montando.
        try:
            page.wait_for_selector(
                'a[data-testid="product-card-container"], [data-testid="product-card"]',
                timeout=15_000,
            )
        except Exception:
            pass
        html = _safe_content(page)
        url = page.url or ""

        if not html:
            print(
                "  ⚠️  Magalu: a busca abriu, mas não consegui LER o HTML "
                "(ProtocolError\n     do rebrowser, duas vezes). Não é "
                "veredito sobre login/bloqueio — rode o --check de novo.\n"
                f"     URL final: {url[:100]}"
            )
            return False

        if MagaluScraper._has_product_markup(html):
            print("  ✅ Magalu OK — a busca renderizou produtos (coleta deve passar).")
            return True

        redirecionou = url.rstrip("/") != _MAGALU_SEARCH_URL.rstrip("/")
        if MagaluScraper._looks_like_login_wall(html, url):
            # A coleta tenta dispensar o modal antes de desistir — reproduzir
            # isso aqui responde se a coleta se viraria sozinha.
            probe = MagaluScraper()
            probe._pw_page = page
            if probe._dismiss_login_wall():
                print(
                    "  ✅ Magalu: era um MODAL de identificação, e ele fecha "
                    "sem login.\n     A coleta dispensa esse modal sozinha — "
                    "deve passar."
                )
                return True
            print("  ❌ Magalu está pedindo LOGIN na busca — é o que derruba a coleta.")
            if redirecionou:
                print(f"     A busca redirecionou para: {url[:100]}")
            else:
                print("     A tela de login veio no lugar da SERP (mesma URL).")
            print(
                "\n     Ação — rode este comando (SEM --check, é ele que espera\n"
                "     você logar; o --check é só a sonda e sai na hora):\n"
                "        python scripts/setup_local_profile.py --site magalu\n"
                "     Depois de logar na janela, volte aqui e dê ENTER."
            )
            dump = _dump_check_html(html)
            if dump:
                print(f"     HTML salvo em: {dump}")
            return False

        print(
            f"  ⚠️  Magalu: a busca abriu ({len(html):,} bytes) mas sem cards de "
            f"produto.\n     URL final: {url[:100]}\n"
            "     Pode ser bloqueio do Akamai ou layout novo."
        )
        dump = _dump_check_html(html)
        if dump:
            print(f"     HTML salvo em: {dump}")
        return False
    except Exception as exc:
        print(f"  [aviso] não consegui abrir a busca da Magalu: {exc}")
        return False
    finally:
        # Fecha a aba da sonda — MAS só se não for a última do Chrome: fechar
        # a única aba fecha a janela inteira, e aí o usuário fica sem onde
        # logar justamente quando o check acabou de pedir login.
        try:
            if page is not None and len(ctx.pages) > 1:
                page.close()
        except Exception:
            pass


def _check_ml_serp(ctx) -> bool:
    """
    Checagem funcional do ML: a lista de Mais Vendidos abre ou cai no gate?

    Reusa o detector do scraper (`MLScraper._gate_reason`) — evidência de card
    antes de string — para não divergir da coleta. Roda com o Chrome em modo
    debug + Playwright conectado, ou seja, nas MESMAS condições do turno.

    Args:
        ctx: BrowserContext já conectado ao Chrome do perfil.

    Returns:
        True se a lista entrega produtos.
    """
    from scrapers.mercado_livre import MLScraper

    page = None
    try:
        page = ctx.new_page()
        # Aquece a home antes, como a coleta (`MercadoLivreBestSellers._abrir`):
        # ir direto à lista com sessão fria cai no gate mesmo logado.
        try:
            page.goto(_ML_HOME, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_load_state("networkidle", timeout=15_000)
        except Exception:
            pass
        page.goto(_ML_CHECK_URL, wait_until="domcontentloaded", timeout=45_000)
        try:
            page.wait_for_selector("div.poly-card, li.ui-search-layout__item", timeout=15_000)
        except Exception:
            pass
        probe = MLScraper.__new__(MLScraper)
        probe._page = page
        motivo = probe._gate_reason()
        html = _safe_content(page)
        if motivo is None and html and MLScraper._has_serp_cards(html):
            print("  ✅ Mercado Livre OK — a lista de Mais Vendidos abriu com produtos.")
            return True
        print(
            "  ❌ Mercado Livre: a lista de Mais Vendidos NÃO abriu "
            f"({motivo or 'sem cards de produto'}).\n"
            f"     URL final: {(page.url or '')[:100]}\n"
            "     A sessão do perfil não vale. Rode de novo SEM --check e\n"
            "     conclua o login (inclusive a verificação de dispositivo):\n"
            "        python scripts/setup_local_profile.py --site mercadolivre"
        )
        return False
    except Exception as exc:
        print(f"  [aviso] não consegui abrir a lista do Mercado Livre: {exc}")
        return False
    finally:
        try:
            if page is not None and len(ctx.pages) > 1:
                page.close()
        except Exception:
            pass


def _wait_process_exit(proc, seconds: float) -> bool:
    """True se o processo terminou dentro do prazo."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            return True
        time.sleep(0.5)
    return proc.poll() is not None


def _porta_e_do_perfil(port: int, profile_dir: Path) -> bool:
    """
    True se o Chrome na porta é o do perfil dedicado.

    Compara o ``--user-data-dir`` da linha de comando do próprio Chrome. Até
    29/12/2026 lia ``DevToolsActivePort``, que o Chrome não grava com porta
    fixa: o Chrome da coleta era sempre tratado como estranho e o login do ML
    nunca abria. A pasta é comparada sem diferenciar maiúsculas no Windows (a
    tarefa agendada usa ``downloads``; o terminal, ``Downloads``).
    """
    linha = os.path.normcase(cdp_command_line(port))
    pasta = os.path.normcase(str(profile_dir)).rstrip("/\\")
    # O que vem depois do caminho tem de encerrar o argumento: `chrome_profile`
    # não pode casar com `chrome_profile_2`.
    return re.search(r'--user-data-dir="?' + re.escape(pasta) + r'[/\\]?("|\s|$)', linha) is not None


def _coleta_em_andamento() -> bool:
    """True se há um `main.py`/`collect_bestsellers.py` rodando nesta máquina.

    Fechar o Chrome derrubaria essa coleta, que só grava no fim. Por isso, sem
    conseguir listar os processos, devolve True: na dúvida, não fecha.
    """
    if os.name == "nt":
        cmd = [
            "powershell", "-NoProfile", "-Command",
            "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" "
            "| ForEach-Object { $_.CommandLine }",
        ]
    else:
        cmd = ["ps", "-eo", "args"]
    try:
        saida = subprocess.run(
            cmd, capture_output=True, text=True, errors="replace", timeout=30,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    # Este próprio script é um processo Python: lista vazia é falha da consulta.
    if not saida.strip():
        return True
    return any(
        re.match(r"(\".*|\S*)python\S*\s.*\b(main|collect_bestsellers)\.py\b", linha, re.I)
        for linha in saida.splitlines()
    )


def _login_sem_debug(port: int, profile_dir: Path, site: str) -> bool:
    """
    Login num Chrome do perfil dedicado SEM porta de debug.

    O login do Mercado Livre não conclui com o DevTools exposto (relato do PC
    coletor, 10/11/2026: o formulário fica preso em
    `/login/identification?challenge_id=...`). Então:

      1. fecha o Chrome de debug que estiver aberto no perfil (o Chrome não
         abre o mesmo perfil duas vezes — viraria só uma aba no processo com
         debug);
      2. abre o perfil SEM a porta; o usuário loga e FECHA a janela (é no
         fechamento que o Chrome grava os cookies em disco);
      3. quem chama reabre com a porta e confere.

    Returns:
        True se o Chrome sem debug abriu e foi fechado pelo usuário.
    """
    cfg = SITES[site]
    if cdp_endpoint_if_up(port) is not None:
        if not _porta_e_do_perfil(port, profile_dir):
            print(
                f"\n  ❌ A porta {port} está com um Chrome de debug que NÃO é o do\n"
                f"     perfil da coleta ({profile_dir}). Não vou fechá-lo.\n"
                "     Feche esse Chrome (ou ajuste RAC_CDP_PORT) e rode de novo."
            )
            return False
        # Por último: identificar o perfil leva segundos, e um turno pode começar aí.
        if _coleta_em_andamento():
            print(
                "\n  ❌ Há uma coleta rodando (ou não consegui conferir), e o login\n"
                "     fecharia o Chrome que ela usa. Espere terminar; sem coleta, feche o\n"
                "     Chrome do perfil à mão e rode de novo."
            )
            return False
        print(
            "\n  Há um Chrome com porta de debug aberto neste perfil — fechando-o\n"
            "  para reabrir o perfil SEM debug (o login do "
            f"{cfg['label']} recusa o modo debug)..."
        )
        if not close_chrome_via_cdp(port):
            print(
                "  ❌ Não consegui fechar esse Chrome. Feche TODAS as janelas dele\n"
                "     (e a coleta, se estiver rodando) e rode este comando de novo."
            )
            return False

    proc = spawn_chrome(port, profile_dir, start_url=cfg["start_url"], debug=False)
    if proc is None:
        return False
    if _wait_process_exit(proc, 3):
        print(
            "\n  ⚠️  O Chrome encerrou logo ao abrir — provavelmente outro Chrome\n"
            "     ainda está usando este perfil e a janela foi parar nele.\n"
            "     Feche todos os Chromes do perfil e rode de novo."
        )
        return False

    print("\n" + "─" * 66)
    print(f"  INSTRUÇÕES — {cfg['label']} (Chrome SEM debug):")
    for linha in cfg["instrucoes"]:
        print(f"   • {linha}")
    print("   • Logou e viu os produtos? FECHE a janela do Chrome (o X) —")
    print("     é no fechamento que o login é gravado no perfil.")
    print("─" * 66)
    while True:
        try:
            input(f"\n  → Pressione ENTER depois de logar e FECHAR o Chrome: ")
        except KeyboardInterrupt:
            print("\n  Cancelado.")
            return False
        if _wait_process_exit(proc, 10):
            return True
        print("  O Chrome ainda está aberto — feche a janela (o X) e dê ENTER de novo.")


def _report_login(port: int, site: str) -> bool:
    """Conecta via CDP (breve) e relata se o site está logado. True se logado."""
    cfg = SITES[site]
    endpoint = cdp_endpoint_if_up(port)
    if endpoint is None:
        print("  [aviso] Chrome não está aberto na porta — não dá pra checar.")
        return False

    sync_playwright, flavor = _import_sync_playwright()
    if sync_playwright is None:
        print("  [aviso] Playwright indisponível — pulei a checagem de cookies.")
        return False

    pw = None
    browser = None
    try:
        pw = sync_playwright().start()
        browser = pw.chromium.connect_over_cdp(endpoint, timeout=15_000)
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        if cfg.get("check") == "serp":
            print(f"\n  Checando {cfg['label']} pela própria busca...")
            return _check_magalu_serp(ctx)
        if site == "mercadolivre":
            # Cookie não basta (o perfil tinha "sessão AUTENTICADA" e caía no
            # gate): a conferência é abrir a lista que a coleta abre.
            cookies = ctx.cookies(cfg["cookie_url"])
            print(f"\n  Cookies {cfg['label']} no perfil: {len(cookies)}")
            print(f"  Checando {cfg['label']} pela lista de Mais Vendidos...")
            return _check_ml_serp(ctx)
        cookies = ctx.cookies(cfg["cookie_url"])
        names = {c.get("name") for c in cookies}
        login_cookies = cfg["login_cookies"]
        logged = any(n in names for n in login_cookies)
        print(f"\n  Cookies {cfg['label']} no perfil: {len(cookies)}")
        if logged:
            present = [n for n in login_cookies if n in names]
            print(f"  ✅ {cfg['label']} LOGADA (cookies de login: {present})")
        elif cfg["obrigatorio"]:
            print(
                f"  ❌ {cfg['label']} ANÔNIMA — nenhum cookie de login "
                f"({'/'.join(login_cookies)}). Faça login na aba e rode de novo "
                "(ou use --check)."
            )
        else:
            print(
                f"  ⚠️  {cfg['label']} ANÔNIMA — funciona na maioria dos dias, "
                "mas é logado que o login gate para de pegar as keywords."
            )
        return logged
    except Exception as exc:
        print(f"  [aviso] não consegui checar o login via CDP: {exc}")
        return False
    finally:
        _release_cdp(pw, browser)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Setup do perfil Chrome dedicado e logado "
            "(Shopee obrigatório; Mercado Livre contra o login gate)."
        ),
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument(
        "--site", choices=("shopee", "mercadolivre", "magalu", "ambos", "todos"),
        default="shopee",
        help=(
            "Onde logar neste perfil:\n"
            "  shopee        (padrão) — obrigatório para a API v4\n"
            "  mercadolivre  — antídoto do login gate / device-verification\n"
            "  magalu        — antídoto do muro de identificação na busca\n"
            "  ambos         — Shopee + Mercado Livre, na mesma janela\n"
            "  todos         — Shopee + Mercado Livre + Magalu"
        ),
    )
    parser.add_argument(
        "--check", action="store_true",
        help="Só relata o status de login do(s) site(s) (abre o Chrome se preciso).",
    )
    parser.add_argument(
        "--no-login", action="store_true",
        help="Só abre o Chrome comum no perfil (aquecer), sem esperar login.",
    )
    parser.add_argument(
        "--com-debug", action="store_true",
        help=(
            "Mercado Livre: loga com a porta de debug aberta (comportamento\n"
            "antigo). Padrão: login num Chrome SEM debug, que o ML aceita."
        ),
    )
    parser.add_argument(
        "--auto", action="store_true",
        help=(
            "Mercado Livre: preenche e-mail/senha do .env (ML_EMAIL/ML_PASSWORD).\n"
            "Atalho — 2FA/verificação de dispositivo você conclui na janela."
        ),
    )
    args = parser.parse_args()

    if args.site == "ambos":
        sites = ["shopee", "mercadolivre"]
    elif args.site == "todos":
        sites = ["shopee", "mercadolivre", "magalu"]
    else:
        sites = [args.site]

    port = _resolve_port()
    profile_dir = _resolve_profile_dir()

    print("=" * 66)
    print("  Setup do perfil Chrome dedicado — RAC Position Tracker")
    print("=" * 66)

    _, flavor = _import_sync_playwright()
    if flavor != "rebrowser-playwright":
        print(
            "\n  ⚠️  AVISO: rebrowser-playwright NÃO está instalado. A COLETA vai\n"
            "     ser detectada pelo Akamai (Magalu/Casas Bahia → 403). Instale:\n"
            "        pip install rebrowser-playwright\n"
            "        python -m rebrowser_playwright install chromium\n"
            "     (O login em si funciona mesmo sem o fork — ele importa na coleta.)\n"
        )

    if find_chrome_exe() is None:
        print(
            "\n  ERRO: Chrome não encontrado. Instale o Google Chrome ou defina a\n"
            "  variável RAC_CHROME_EXE com o caminho do chrome.exe."
        )
        return 2

    print(f"  Perfil : {profile_dir}")
    print(f"  Porta  : {port}")

    # --check: só relata (abre o Chrome se ainda não estiver aberto).
    if args.check:
        if cdp_endpoint_if_up(port) is None:
            spawn_chrome(port, profile_dir, start_url=SITES[sites[0]]["start_url"])
            _wait_cdp(port, seconds=15)
        # Exit code reflete o login — automação pode confiar no status.
        status = [_report_login(port, s) for s in sites]
        return 0 if all(status) else 1

    def _sem_debug(site: str) -> bool:
        # --auto digita via CDP, então precisa da porta; --com-debug é o escape.
        return (
            SITES[site].get("login_sem_debug", False)
            and not args.com_debug
            and not args.auto
            and not args.no_login
        )

    # Abre o Chrome comum já no site (se já houver um aberto no perfil, a URL
    # abre nele). NENHUM cliente CDP conectado agora → login humano/Google passa.
    primeiro = SITES[sites[0]]
    if _sem_debug(sites[0]):
        pass  # o loop abaixo abre o Chrome sem debug
    elif cdp_endpoint_if_up(port) is not None:
        print(
            f"\n  Chrome já está aberto neste perfil — abrindo {primeiro['label']} nele."
            "\n  (Extensões abrindo abas sozinhas? Feche ESTE Chrome e rode de novo:"
            "\n   um Chrome novo sobe com --disable-extensions. Para mantê-las,"
            "\n   exporte RAC_CHROME_KEEP_EXTENSIONS=1.)"
        )
    if not _sem_debug(sites[0]):
        spawn_chrome(port, profile_dir, start_url=primeiro["start_url"])

    if args.no_login:
        # Confirma que o Chrome subiu de fato (porta de debug acessível) antes
        # de reportar sucesso — evita falso "Chrome aberto".
        if _wait_cdp(port, seconds=15):
            print("\n  ✅ Chrome aberto (modo --no-login). Feche quando quiser.")
            return 0
        print(
            "\n  ❌ O Chrome não expôs a porta de debug. Feche Chromes abertos "
            "nesse perfil (ou ajuste RAC_CDP_PORT) e tente de novo."
        )
        return 1

    status = []
    for i, site in enumerate(sites):
        cfg = SITES[site]
        if _sem_debug(site):
            if not _login_sem_debug(port, profile_dir, site):
                status.append(False)
                continue
            # Reabre COM a porta (o perfil da coleta) e confere nas condições
            # do turno: Chrome em debug + Playwright conectado.
            print("\n  Reabrindo o perfil com a porta de debug para conferir...")
            spawn_chrome(port, profile_dir, start_url=cfg["start_url"])
            if not _wait_cdp(port, seconds=20):
                print("  ❌ O Chrome não expôs a porta de debug ao reabrir.")
                status.append(False)
                continue
            status.append(_report_login(port, site))
            continue
        if i > 0 and cdp_endpoint_if_up(port) is None:
            spawn_chrome(port, profile_dir, start_url=cfg["start_url"])
            _wait_cdp(port, seconds=15)
        elif i > 0:
            # abre o próximo site na MESMA janela (perfil já quente)
            spawn_chrome(port, profile_dir, start_url=cfg["start_url"])

        if args.auto and site == "mercadolivre":
            _wait_cdp(port, seconds=15)
            print(
                "  [--auto] Atenção: o --auto digita via porta de debug, e o ML\n"
                "  costuma recusar o login nesse modo. Se travar em\n"
                "  /login/identification, rode SEM --auto (login sem debug)."
            )
            _ml_auto_login(port)

        print("\n" + "─" * 66)
        print(f"  INSTRUÇÕES — {cfg['label']}:")
        for linha in cfg["instrucoes"]:
            print(f"   • {linha}")
        print("   • Deixe o Chrome ABERTO e volte aqui.")
        print("─" * 66)
        try:
            input(f"\n  → Pressione ENTER depois de logar em {cfg['label']}: ")
        except KeyboardInterrupt:
            print("\n  Cancelado (o que você já logou fica salvo no perfil).")

        status.append(_report_login(port, site))

    logged = all(status)
    print(
        "\n  Pronto. O login fica salvo no perfil dedicado. Rode a coleta com:\n"
        "\n    scripts\\collect_local_authenticated.bat 1     (jeito recomendado)\n"
        "\n  Ou manualmente. ATENÇÃO à sua shell:\n"
        "    PowerShell:  $env:RAC_LOCAL_CHROME=\"1\"; python main.py "
        "--platforms ml magalu shopee casasbahia --pages 1\n"
        "    cmd.exe   :  set RAC_LOCAL_CHROME=1 && python main.py "
        "--platforms ml magalu shopee casasbahia --pages 1\n"
        "  (No PowerShell, `set VAR=1` NÃO exporta env — tem que ser `$env:`.)\n"
        "\n  Dica: deixe este Chrome ABERTO — a coleta reaproveita ele "
        "(perfil quente)."
    )
    return 0 if logged else 1


if __name__ == "__main__":
    sys.exit(main())
