# RAC Position Tracker — Development Guidelines & Standards

> **Project:** RAC Position Tracker — Retail Analytics & Competitive Intelligence  
> **Domain:** Buy box, sellers & competitive insights for the air conditioning market in Brazil  
> **Stack:** Python 3.10+, Playwright, curl_cffi, BeautifulSoup, Pandas, Supabase, Streamlit  
> **Sub-projeto:** `magalu_shopee/` — Node.js/TypeScript + Puppeteer (Shopee — fallback)  
> **Status:** ✅ Production | PC Coletor (Windows, IP residencial) + GitHub Actions (Amazon, PriceTrack, supervisão)  
> **Versão:** v5.7 (Out/2026) | **Última atualização:** 31 de Dezembro de 2026
>
> **Leia junto:** o `README.md` da raiz descreve o estado atual para quem chega
> ao projeto (o que é, como instalar, como usar). Este arquivo guarda as
> **regras duras** e o porquê de cada decisão.

---

## 🎯 Foco da coleta (Mai/2026): Buy Box & Sellers, não preço

O protagonista da coleta deixou de ser **preço** e passou a ser **competição
por buy box e inteligência de sellers**. Preço continua coletado, porém como
campo secundário. Campos de insight em todo registro: `Buy Box Seller`,
`Qtd Sellers`, `Tipo Seller`, `Reputação Seller`, `Patrocinado?`.

**8 grupos de plataforma (Set/2026 — dealers voltaram):** Mercado Livre, Amazon,
Google Shopping, Magalu, Casas Bahia, Shopee, Leroy Merlin **e os dealers**.
APIs JSON são preferidas ao DOM — expõem o array de sellers e o vencedor da buy
box diretamente.

> **Coletor local + 3 turnos (Set/2026):** a coleta de oferta/posição roda **no
> PC coletor** (Windows, IP residencial), em **três turnos por dia** — 08:00
> (Abertura), 14:00 (Tarde) e 20:00 (Fechamento). O cron do `collect.yml` e a VM
> Oracle seguem **desligados** como coletores. **Exceção: a Amazon.** Desde
> Set/2026 ela saiu da varredura do PC e virou um coletor **Amazon-only no
> GitHub Actions** (`.github/workflows/collect_amazon_sellers.yml`), nos mesmos
> três turnos, abrindo o **PDP de cada item** para ler a buy box (alimenta o
> `seller_app`). A Amazon roda de IP de datacenter e a leitura de buy box é cara
> (um PDP por item), então isolá-la na nuvem deixa o PC leve; o turno é cravado
> por `RAC_TURNO` e o **dia** por `RAC_DATA`, calculado do cron por
> `utils/cron_schedule.py` nos runs agendados — dispatch manual segue o relógio (o cron do Actions atrasa — 9–13h em 07/12/2026, e o
> run que passava da meia-noite gravava o dia seguinte). Um turno = um dono: a posse da
> Amazon migrou para os jobs `gh_amazon_*` em `utils/pipeline_registry.py`.
> **Mais Vendidos** segue coletado (ver a seção abaixo), mas fora do Task
> Scheduler. Agendamento local em `scripts/setup_local_scheduler.ps1`.

```bash
# Plataformas ON em ACTIVE_PLATFORMS (dealers incluídos). `--platforms all` é diferente:
# todo o registry exceto ml_api, ignorando ACTIVE_PLATFORMS (inclui Fast Shop)
python main.py --pages 2

# Plataformas individuais
python main.py --platforms casasbahia --pages 1   # VTEX IS + warm-up Akamai
python main.py --platforms shopee --pages 1        # API v4 (requer sessão)
python main.py --platforms magalu --pages 2        # curl_cffi/browser

# Shopee — capturar sessão antes (cookies SPC_*/csrftoken expiram em horas)
python utils/session_grabber.py --site shopee
```

### Mais Vendidos — ✅ COLETANDO (corrigido em 04/09/2026)

> **Correção:** esta seção afirmava que a coleta tinha sido desligada em
> Set/2026. **Está errado — ela roda e grava no Supabase todo dia.** Conferido
> no banco em 04/09/2026: 20 dos últimos 21 dias com dado (único buraco:
> domingo 30/08 — e não é padrão de fim de semana, porque domingo 23/08 veio
> com 360 linhas), ~350 linhas/dia, 13 fontes reportando, incluindo o próprio
> dia da conferência.
>
> O que de fato saiu foi o **agendamento**: a tarefa `RAC_Bestsellers` não
> está no Task Scheduler (o `setup_local_scheduler.ps1` ainda a remove como
> legado) — a coleta acontece por disparo no PC coletor
> (`scripts\collect_bestsellers.bat`).
>
> **Atualização (Out/2026):** o job `local_bestsellers` **já está** no
> `pipeline_registry.py` (dias úteis, 09:30 BRT, deadline generoso), então um
> dia em que a coleta INTEIRA não roda vira alerta no `pipeline_watch.py`.
> **Desde 29/10/2026 ele também cobra fonte por fonte**
> (`bestsellers/cobertura.py`): lista que fica fora de ≥ 2 dias de coleta
> seguidos — dias em que OUTRAS fontes gravaram — vira alerta 🟠 no Telegram
> (exit 2, mesmo crônica). Foi assim que a **Leroy Merlin, parada desde
> 07/10/2026**, apareceu. Causa (10/11/2026): a réplica Algolia
> `production_products_most_sales` passou a responder 200 com 0 hits; a fonte
> agora descobre a réplica de "Mais vendidos" na própria prateleira (Chrome
> local, ordenação confirmada no controle da tela) e falha alto se não achar. As que nunca coletaram vão só para o relatório
> (`nunca_coletaram` no JSON). Desde
> Dez/2026 roda como estágio E, depois da manhã em dia útil (em dezembro só
> houve dado em 08, 15 e 16).
>
> **E somem.** Das 20 fontes de `bestsellers/config.py`, **7 não gravam uma
> única linha**, e nunca gravaram em toda a história da tabela:
> `casasbahia`, `frigelar`, `arcerto`, `dufrio`, `centralar`, `leveros`,
> `ferreiracosta`. Das 5 fontes de `referencia = relevancia`, só `engage`
> funciona — as outras 4 estão mudas. O job termina verde, o painel mostra 13
> fontes, e ninguém é cobrado pelas 7 ausentes: exatamente o modo de falha do
> Google Shopping em agosto.
>
> **Prioridade (decisão do mantenedor, Set/2026):** as 6 ausências de **site
> próprio** (Frigelar, Ar Certo, Dufrio, Central Ar, Leveros, Ferreira Costa)
> **não são prioridade** — no site próprio o lojista joga sozinho e controla a
> vitrine inteira, então ranking ali não é inteligência competitiva. A ausência
> que importa é **Casas Bahia**, que é marketplace e é onde a disputa acontece
> de verdade. Ela nunca coletou.
>
> **Causa (10/11/2026):** a Casas Bahia saiu da VTEX (URL de produto virou
> `/<slug>/p/<id>`). Efeito também na coleta de OFERTA: o fallback VTEX
> (`sellers[]`/buy box) segue no código de `scrapers/casas_bahia.py`, mas em
> produção (09–10/11/2026) não devolveu nada — 254–310 linhas/turno, todas pelo
> DOM, 0 com buy box. A API IS `orders_desc` responde 200 com a vitrine em HTML — não é
> Akamai e sessão não resolve. A fonte agora lê a **vitrine** no Chrome real,
> com a ordenação "Mais vendidos" **confirmada** (rótulo selecionado na tela ou
> parâmetro que o próprio site escreveu na URL); sem confirmação não grava nada
> (regra das duas referências). Sem `seller` — o DOM não traz `sellers[]`.
> **Exige `RAC_LOCAL_CHROME=1`** (ou `RAC_CDP_URL`): sem Chrome real a fonte cai
> no replay VTEX via curl_cffi, que falha com "API VTEX respondeu HTTP 200
> (CT=text/html)" — o remédio é ligar o Chrome local, não recapturar sessão.

A coleta de OFERTA mede preço, posição e buy box; ela **não contém volume de
venda**. As listas "Mais Vendidos" dos varejistas são a **única variável de
resultado** disponível no nível do SKU, alimentando análises diárias, semanais
e mensais de **ganho/perda de share de topo de ranking**.

**Módulo:** `bestsellers/` — 6 sources artesanais (Amazon, ML, Magalu, Casas
Bahia, Shopee, Leroy Merlin) **+ 14 dealers genéricos** (Ago/2026) via dois
coletores dirigidos por `config.COLETA`: VTEX (`sources/vtex_generic.py`, API
de catálogo) e HTML/JSON-LD (`sources/html_generic.py`, para lojas não-VTEX).

```bash
python scripts/collect_bestsellers.py                    # coleta do dia + brief diário
python scripts/collect_bestsellers.py --plataformas dufrio webcontinental  # dealers avulsos
python scripts/collect_bestsellers.py --relatorio semanal  # evolução (não coleta)
python scripts/collect_bestsellers.py --relatorio mensal --ultimos 6
python scripts/collect_bestsellers.py --importar-xlsx ./uploads --data 2026-08-10  # backfill (diretório + data)
```

Tabela `bestsellers` — migrações `011_bestsellers_diario.sql` +
`013_bestsellers_referencia.sql` (coluna `referencia`).
Cadência obrigatória: todo dia útil **09:30 BRT** (Amazon recalcula ranking de hora em hora).

**Buy box da Amazon — PDP a cada execução (Ago/2026) 🆕** A SERP de mais
vendidos não imprime "Vendido por": o PDP é o único lugar onde a buy box
existe. `bestsellers/sources/amazon.py` abre o PDP de **cada item do ranking,
toda execução** — `seller` é a **observação do dia**, não atributo fixo do
produto, e é assim que se vê a buy box mudar de dono. **Regra dura:** esta
fonte **não** usa o cache `data/amazon_sellers.json` (o `AmazonSellerCache` não
tem validade e devolveria para sempre o vendedor da 1ª resolução — do 2º dia em
diante a série gravaria um vencedor que ninguém observou). O único cache é por
execução: ASIN repetido entre páginas custa um PDP só. Ligado por padrão;
`RAC_BESTSELLERS_AMAZON_PDP=0` desliga e `RAC_BESTSELLERS_AMAZON_PDP_BUDGET`
impõe teto. **Custo:** ~30–60 PDPs por run (2–5s de intervalo cada), somando
alguns minutos à rotina das 09:30 — dimensione a janela do Task Scheduler.

**Duas referências (Ago/2026):** cada lista carrega `referencia` =
`mais_vendidos` (loja expõe ordenação por vendas) **ou** `relevancia` (a loja
só tem a ordem de destaque do algoritmo — proxy, NÃO é venda). **Regra dura da
separação:** as duas referências **nunca se misturam** num mesmo número —
séries próprias, segmentos próprios no painel. Dealers de relevância: Dufrio,
Central Ar, Leveros, Ferreira Costa, Engage. Os demais dealers novos (Web
Continental, Frio Peças, Clima Rio, Ar Certo, Polo Ar, Bel Micro, Fast Shop,
Bemol, Frigelar) são `mais_vendidos`. **Todos são novos e sem as 3 leituras de
validação** (regra de `sources/__init__.py`) — tratar como provisório; de IP
de datacenter muitos vêm bloqueados, a coleta oficial roda do PC coletor.

**Regra dura:** ranking é ORDINAL — nunca soma entre plataformas, nunca vira
share de mercado (isso vem de GfK/Neotrust). KPI: % Midea no top 10 por
plataforma + delta vs período anterior.

**📡 Radar de marcas (Out/2026) 🆕** — `bestsellers/radar.py`. O GfK de
set/2026 mostrou Philco e Agratto ganhando share online; o sinal estava no
banco semanas antes e o painel só media a Midea. O radar mede, para TODAS as
marcas, o share de topo **dentro de cada plataforma** nos últimos 7 dias contra
os 28 anteriores (semanas inteiras), e agrega só **em quantas plataformas** a
marca subiu/caiu (±5 p.p.) — nunca soma posições. Status SUBINDO (2+ praças),
ATENÇÃO (1 praça com salto ≥ 10 p.p. ou tração de avaliações/vendidos), MISTO,
CAINDO. Sinais de tração: avaliações novas/dia (mesmo anúncio), vendidos/mês
(só Shopee, base mensal), preço dos mesmos anúncios. Backtest em 12/09/2026:
Philco SUBINDO, Agratto +13,5 p.p. no Magalu, Grupo Midea fora do top 10 do
Magalu. Onde ler: aba **📡 Radar** da página 🥇 Mais Vendidos; seção no brief
diário (e Telegram com `--notificar`); `python scripts/collect_bestsellers.py
--relatorio radar [--data AAAA-MM-DD] [--notificar]`.

**Adicionar dealer VTEX/HTML:** registrar a fonte em `bestsellers/config.py`
(`SOURCES` com a `referencia` certa) e a `ColetaSpec` em `COLETA` — o coletor
genérico e o registro em `SOURCE_CLASSES` se resolvem sozinhos, sem novo
arquivo.

**Agendamento Windows (Task Scheduler) — atual (Dez/2026):** três tarefas de
coleta de oferta/posição, todas rodando a varredura completa (todas as
plataformas, 2 páginas, todas as keywords; dealers só 1×/dia e 1 página — ver
"Turno longo e PC fora do ar", regra 4):
`RAC_Local_Manha` 08:00 (Abertura), `RAC_Local_Tarde` 14:00 (Tarde) e
`RAC_Local_Noite` 20:00 (Fechamento), cada uma com catch-up no logon dentro da
sua janela (8–11h / 12–17h / 18–23h). Depois da coleta, cada turno roda o
estágio C (`build_seller_offer_daily.py --heartbeat`) e o da noite também o
estágio D (poda `history_cli.py tier --dataset all --confirm --heartbeat`).
A tarefa `RAC_Bestsellers` não existe: Mais Vendidos roda como estágio E do turno
da manhã, em dia útil (`RAC_BESTSELLERS_POS_MANHA=0` desliga).
Setup: `scripts\setup_local_scheduler.ps1`; diagnóstico:
`scripts\check_local_scheduler.ps1`.

**Valição:** Filtros anti-spam (título vazio, caracteres proibidos, duplicado
entre SKUs, marca fora do escopo). Parser por plataforma em `bestsellers/sources/`.
Relatório Telegram + resumo JSON em `logs/bestsellers_*.json`.

**Leitura no dashboard:** página **🥇 Mais Vendidos** (`streamlit run app.py`,
grupo INSIGHTS) — KPI do dia com delta contra o mesmo dia da semana, evolução
semanal/mensal, ranking por plataforma, mapa competitivo, portões de validação
e o brief. Mostra a UNIÃO de Supabase + `master_bestsellers.csv` (dedup por
data+plataforma+rank, banco vence; CSV bruto do dia como último recurso) e diz
quantos dias vieram de cada fonte. **RLS:** leitura pela `anon`
liberada em 18/08/2026 (migração 012 aplicada); a **escrita** segue exigindo
`service_role` — coleta com chave `anon` grava CSV e master e deixa o banco
para trás em silêncio (`scripts\check_local_scheduler.ps1` confere a chave).

### Magalu — automatizado (não mais via extensão Chrome) 🆕 Local Browser + Playwright Runtime

`scrapers/magalu.py` (curl_cffi + browser persistente, Akamai bypass) é o
caminho oficial. Roda sem intervenção via `python main.py --platforms magalu`.

**Novo (Ago/2026):** `scrapers/local_browser.py` gerencia o browser local (CDP via
`rebrowser-playwright`) com **auto-recuperação** e fallback inteligente:

1. **LocalBrowser singleton:** uma única instância do Chrome+CDP reutilizável
2. **Auto-recuperação:** Se o CDP morre, reconecta automaticamente
3. **Handle compartilhado:** um único handle Playwright para toda a sessão
4. **Fallback automático:** CDP bloqueado → curl_cffi; curl_cffi bloqueado → HTTP 403 silencioso
5. **PlaywrightRuntime:** sincronização de acesso ao sync_playwright em ambiente multi-thread

Como funciona o `scrapers/magalu.py`:
1. Tenta via **LocalBrowser (Chrome+CDP)** para máxima compatibilidade
2. Se bloqueado: `curl_cffi` com `impersonate="chrome124"` (TLS handshake real)
3. Warm-up na home → Akamai emite cookies frescos
4. Extrai BUILD_ID do Next.js (`__NEXT_DATA__`)
5. Bate em `_next/data/{BUILD_ID}/busca/{slug}.json` — JSON puro
6. Fallback HTML: scraping + extração de `__NEXT_DATA__` embutido

Detecção de bloqueio fail-fast: HTTP 403, response <1KB, ou strings Akamai.
Circuit breaker: aborta após 5 keywords 100% bloqueadas (evita spin).

**Setup Windows:**
```powershell
python scripts\setup_local_profile.py  # Lança o Chrome do perfil dedicado
PowerShell -ExecutionPolicy Bypass -File scripts\setup_local_scheduler.ps1
```

**Troubleshooting:**
- Chrome fechou? Diagnóstico: `scripts\check_local_scheduler.ps1`
- Mode local falha de forma consistente? Prefira IP residencial + curl_cffi

---

### Confiabilidade da pipeline — quem rodou, quem não rodou (Ago/2026) 🆕

**Mapa completo:** `docs/MAPA_COLETAS.md` (o que roda no PC, no Actions e na VM,
e por quê). **Contrato em código:** `utils/pipeline_registry.py`.

Todo monitor do projeto perguntava "o dado chegou?". Nenhum perguntava **"quem
prometeu rodar e não rodou?"** — e três falhas de agosto passaram por essa
fresta: o import do PriceTrack começou 13h atrasado e o briefing das 07:00 saiu
com preço de D-2; Google Shopping ficou ~1 mês zerada com `collect.yml` verde em
221 runs; a coleta de dealers da VM Oracle parou sem que nada soubesse que
aquela máquina existia.

```bash
python scripts/pipeline_watch.py            # quem não bateu ponto hoje
python scripts/briefing_gate.py             # o dado de D-1 está fresco?
python scripts/pipeline_heal.py --dry-run   # o que a contenção faria
```

**Livro-razão (`pipeline_heartbeat`, migração 015):** cada executor grava início
e fim. O lançador só exporta `RAC_JOB_ID`; `main.py` e `collect_bestsellers.py`
batem o ponto sozinhos, com contagem por plataforma e a lista das que vieram
**ZERADAS**. Ausência de batida até o `deadline_min` do contrato = **NÃO
EXECUTOU** (dead man's switch: o silêncio é que dispara o alarme).

**Regras duras:**
1. Uma plataforma tem **um dono por turno** em `JOBS`. Órfã ninguém cobra (foi o
   caso dos dealers); com dois donos, o mesmo buraco gera dois alertas — e
   alerta duplicado é o primeiro passo para alerta ignorado.
   `tests/test_pipeline_registry.py` reprova o PR nos dois casos.
2. **Cron do Actions é best effort.** Nunca agende em minuto `0` a menos de duas
   horas de quem consome o dado. O PriceTrack virou escada de três tentativas
   (03:20/04:20/05:20 BRT) + portão às 06:35.
3. **Coleta de marketplace não é auto-disparada.** No executor errado devolve
   zero linha com cara de sucesso — o próprio modo de falha que isto combate.
   Cura automática só para o que é idempotente, barato e do lado certo da rede
   (na prática: reimport do PriceTrack).
4. **Batida de ponto nunca derruba coleta.** Falha do livro-razão é absorvida e
   espelhada em `logs/heartbeat.jsonl`.

**Queda brusca de volume (Out/2026):** o supervisor também marca plataforma
**DEGRADADA** quando ela fica abaixo de **20% da mediana** do mesmo turno (7
dias normais anteriores) em **≥ 2 turnos** no mesmo dia. Foi o caso do ML de
09–14/10/2026, com 0–136 linhas por turno contra ~5.000: como quase nunca
zerava, nada alarmou durante 5 dias. A lógica pura fica em `utils/volume_drop.py` e lê
o `detail` das batidas (uma consulta; `coletas` teria a gravação dupla até
30/09). Ela avalia só o dono de cada (plataforma, turno) e pula batida
FAILED/PARTIAL/0 linhas, que já são alertadas no job. Só a plataforma ZERADA
**crônica** (≥ 3 dias) sai da lista, para não haver alerta duplicado — e herda
a evidência do scraper (o comando de remediação). A zerada de 1–2 dias **fica**
como DEGRADADA: até 27/10/2026 ela também saía e, como zerada recente não vai
ao Telegram, o ML com sessão expirada (25–27/10) passou sem alerta. A mediana não aprende com dia
degradado (senão o alarme se calaria sozinho). Se a checagem falhar, o
supervisor só registra um aviso e não fica cego. `--sem-queda-volume` desliga.

---

## Turno longo e PC fora do ar (Dez/2026) 🆕

Roteiro de retorno: `docs/RETORNO_PC_COLETOR.md`. O PC ficou desligado de 17 a
28/12/2026 e a revisão do livro-razão mostrou defeitos que já existiam antes.

**Regras duras:**
1. **Turno e dia são do INÍCIO do run** (`main._turno_do_inicio` crava
   `RAC_TURNO`/`RAC_DATA`). O turno do PC leva 3h30–5h; lido do relógio linha a
   linha, a cauda (Leroy/dealers) virava o turno seguinte. Linhas de 09/11 a
   16/12/2026 não foram corrigidas.
2. **Fato do seller ANTES da poda.** `coletas` guarda 2 dias; dia podado sem virar
   `seller_offer_daily` some do `seller_app`. `build_seller_offer_daily.py`
   recomeça no último dia materializado e nunca reprocessa dia já podado (a RPC
   apagaria o fato).
3. **A poda tem reserva na nuvem:** `manutencao_banco.yml` (10:23 BRT) roda C e D
   só se faltar SUCCESS do fato ou da poda de ontem para cá (`forcar=true` no
   disparo manual ignora a guarda).
4. **Dealers: 1×/dia, 1ª página** (31/12/2026). O primeiro turno do dia coleta; os
   seguintes só tentam quem ainda não trouxe linha hoje (manhã perdida se recupera à
   tarde). O contrato cobra dealers só da manhã. Ordem "mais vendidos" só onde o site
   obedece ao parâmetro (nota em `DEALER_CONFIGS`). Run manual ignora a regra.
   **Dealer cronicamente zerado também é tentado 1×/dia** (`utils/dealer_health.py`: 6
   tentativas seguidas sem linha; `RAC_DEALER_PAUSA=0` desliga). Só em run agendado
   (`RAC_JOB_ID`); turno em que nenhum dealer trouxe dado não conta. Pulado, entra
   em `PULADOS HOJE: N dealers` no `detail` (nomes no log); tentado e vazio, em `ZERADAS`.
5. **Amazon no horário:** `scripts/disparar_amazon.py` faz `workflow_dispatch` no
   início do turno (exige `RAC_GH_PAT` no `.env` do PC); o cron é a reserva.
6. **Mais Vendidos** roda encadeado à manhã (estágio E, dia útil), não em tarefa
   própria: às 09:30 o Chrome ainda está com a coleta das 08:00. É pulado se a
   manhã falhar ou terminar às 14h ou depois. Só roda de novo junto com uma manhã
   refeita dentro da janela; se ele próprio falhar, não há nova tentativa no dia.
   O supervisor cobra a ausência mesmo com `RAC_BESTSELLERS_POS_MANHA=0` (o Actions não vê o PC).
7. **O turno pede ao Windows para não dormir** (`utils/keep_awake.py`): em 01/01/2027 ele
   suspendeu às 13:08, entre o CSV e o upload, e acordou às 15:54. Todo programa
   dos estágios B–E chama `manter_acordado()`; se o Windows recusar, sai aviso
   `[Energia]` no log e a coleta segue. Não cobre tampa fechada nem botão de
   energia: no PC, `powercfg /change standby-timeout-ac 0`.

---

## Track Position Seller — painel do lojista (`seller_app/`) 🆕 (Set/2026)

**O que é:** app **Streamlit separado**, publicado como Fase 1 do spin-off
documentado em `docs/TRACK_POSITION_SELLER.md`. Inverte o sujeito da análise:
o `app.py` da raiz responde "como a Midea está indo?" (indústria, chave que lê
tudo); o `seller_app/` responde "como EU estou indo contra quem vende a mesma
coisa que eu?" (o lojista/dealer, chave `anon` só-leitura). **A fronteira é a
chave e a policy de RLS, não um `if` no código** — colocar uma página de
tenant dentro do `app.py` transformaria isolamento em bug de filtro.

**Camada de dados** (migrações `docs/migrations/016_seller_offer_daily.sql` +
`017_seller_offer_daily_correcoes.sql`, ambas aplicadas em produção em
04–05/09/2026):

- `seller_offer_daily` — fato diário com sujeito seller, grão
  `(data, turno, plataforma, offer_key, seller_canonical)`. Reprocessado de
  `coletas` (nenhuma linha de `coletas` sai do banco) pela função
  `refresh_seller_offer_daily(data)`, chamada por
  `scripts/build_seller_offer_daily.py`. A 017 corrigiu 7 defeitos da 016 —
  o mais grave era comparar turno como **texto** (`'Abertura' < 'Fechamento'
  < 'Tarde'` alfabeticamente), o que fazia a busca por "detentor anterior"
  casar Tarde com o Fechamento do mesmo dia (6h no futuro) e gravar viradas de
  buy box na ordem errada. `turno_ordinal()` resolve.
- `seller_coverage_daily` — turno observado vs. não observado. Existe para a
  mesma razão do `pipeline_heartbeat`: **silêncio não é mudança de mercado**
  (§2.9 do documento) — sem esta tabela, um bloqueio do Magalu às 14h faria o
  painel do tenant ler "seus concorrentes sumiram e você ganhou 100% da BB".
- `v_seller_buybox_share` — share de buy box por seller/plataforma/dia;
  alimenta o seletor de sellers e o ranking por plataforma.

```bash
# Popular/atualizar o fato — requer SUPABASE_KEY service_role (escrita negada
# por ausência de policy à chave anon, mesmo modo de falha da migração 012)
python scripts/build_seller_offer_daily.py                  # ontem e hoje
python scripts/build_seller_offer_daily.py --desde 2026-08-28
python scripts/build_seller_offer_daily.py --so-sync        # só sincroniza referências

# Sincronizado a cada execução: plataforma_superficie ← utils.seller_surface,
# seller_depara ← utils.seller_names.SELLER_GROUPS — sem isso Web Continental
# vira 5 sellers e o share mente sobre quem lidera.

# Rodar o painel
pip install -r seller_app/requirements.txt
streamlit run seller_app/app.py
```

**`seller_app/app.py` — selo de cobertura + 4 KPIs com comparação + 6 abas
(Nov/2026, `docs/UX_PAINEIS.md`):** 🎯 Onde agir (perdas com o preço de quem
levou × o seu último) · 📈 Share · 🏆 Ganhos e perdas (evento, não foto — a
SERP só mostra o detentor atual, nunca o perdedor) · 🏷️ Marcas e posição ·
🥊 Ranking · 🩺 Cobertura. Contas puras em `seller_app/seller_insights.py`; as
cores de plataforma espelham `utils/ui_tokens.py` (teste reprova divergência). Só
`superficie == "marketplace"` e ofertas com `identidade_suspeita == False`
entram nos KPIs — loja própria é campeonato que o lojista joga sozinho, e
chave de oferta colapsada não pode virar numerador nem denominador.

**Segurança:** `SUPABASE_ANON_KEY` (nunca `service_role`) + RLS com policy de
leitura liberada só nestas 3 tabelas/views. Secret `SELLER` opcional trava a
instância num lojista (uso: instância dedicada por tenant); ausente, abre
seletor livre entre todos os sellers com dado na janela (uso: demo
compartilhada). **Regra dura:** `SELLER` é comparado **literalmente** contra
`seller_canonical`, e a canonização aposenta grafias (`Comprebel` → `Bel
Micro`, `GoCompras` → `Denteck` em 05/09/2026; `Clima Rio - Ar Condicionado` →
`Clima Rio`, `Refricril Refrigeração`/`Refricril Ar Condicionados` → `Refricril`
e +70 grafias de lojas oficiais/slugs em 08/10/2026) — secret na grafia velha faz o
PostgREST devolver `[]` com HTTP 200 e o painel parece vazio sem erro nenhum;
o próprio app detecta esse caso e avisa na tela.

**Deploy:** Streamlit Community Cloud (gratuito, apontando para
`seller_app/app.py`) — passo a passo e checklist de segurança em
`seller_app/README.md`.

✅ **Job no `pipeline_registry.py` (Set/2026):** `local_seller_fact` bate ponto
no livro-razão. `build_seller_offer_daily.py` roda como **estágio C** do
`local_scheduled_collect.bat` — após a coleta de cada turno, no PC coletor — com
`--heartbeat`. É idempotente por data e materializa "ontem e hoje", então a
rodada da **noite** fecha o dia inteiro (3 turnos locais + a Amazon do Actions,
que pode chegar atrasada) e a da manhã seguinte recupera Amazon que caiu tarde.
Sem essa batida, uma falha silenciosa do build congelava o painel (contagens que
não mudam com o range, buy box da Amazon fora do ranking) sem alarme nenhum —
exatamente o modo de falha do `bestsellers`. O supervisor (`pipeline_watch.py`)
agora cobra a ausência. Requer `SUPABASE_KEY` service_role no `.env` do PC (a
chave `anon` grava nada em silêncio).

---

---

## Cockpit do Trade + filtros globais únicos (Set/2026) 🆕

**O que mudou no `app.py`:** a página inicial virou **🏠 Cockpit do Trade**
(definições em `docs/COCKPIT_TRADE.md`) e os filtros globais passaram a valer
para **todas** as páginas (`docs/DASHBOARD_FILTERS.md`).

**Por quê (validado contra o banco em 30/09/2026):**
- O Overview antigo lia com teto de 15 mil linhas no banco + 15 mil no
  histórico — "Registros (8d) = 30,000" era o teto; com ~35 mil linhas/dia,
  todo gráfico via ~1 dia, escolhido pela ordem de inserção.
- **Cada turno do PC coletor entrava DUAS vezes em `coletas`**: o `main.py`
  grava com run_id UUID4 e o reforço `upload_csv.py` do
  `collect_local_authenticated.bat` regravava o mesmo CSV com run_id UUID5 (do
  nome do arquivo). Como `run_id` está na chave única, o upsert não
  deduplicava. Corrigido na origem por `utils/run_sidecar.py` (o `main.py`
  grava `<csv>.run_id`; quem reenvia reusa). **As linhas já duplicadas no banco
  e no Parquet continuam lá** — quem lê precisa deduplicar
  (`utils.shelf_insights.dedup_snapshot` ou `_filter_latest_run`).
- O filtro "Keywords" misturava buscas genéricas, buscas de marca e 17
  **vitrines de dealer** (`keyword = 'WebContinental'`, `categoria = 'Dealers'`).
- Os filtros globais só valiam no Overview; as outras 10 páginas tinham o
  próprio Período (7/14/30 dias) e ignoravam o global.
- Google Shopping gravava 82% dos sellers como "`<loja>e mais`" ("Magalue
  mais") e o fallback do PDP da Amazon gravava o byline da marca ("Visite a
  loja PHILCO") como vencedor da buy box.

**Módulos novos (puros, testados):**
- `utils/keyword_taxonomy.py` — tipo de busca: Genérica (batalha) / Marca
  própria (defesa) / Marca concorrente (conquista) / Vitrine de dealer.
- `utils/shelf_insights.py` — dedup, share de prateleira, batalha por keyword,
  buy box das ofertas Midea, preço de vitrine por BTU, cobertura e alertas.
- `utils/run_sidecar.py` — run_id que viaja com o CSV.

**Regras duras:**
1. **Share de prateleira só em busca genérica** (`BRAND_NEUTRAL_CATEGORIES`).
   Busca de marca tem leitura própria (defesa/conquista), nunca soma no KPI.
2. **Comparação entre dias só nos mesmos turnos E nas mesmas buscas** por
   plataforma (`comparable_days`); turno com coleta parcial (< 30% do melhor
   turno da plataforma) sai e vira ressalva — silêncio não é mercado.
3. **Buy box das ofertas Midea só com `buy_box_seller` observado.** O `seller`
   é placeholder em Amazon ("Amazon") e Casas Bahia sem buy box ("Casas
   Bahia"); oferta sem buy box entra na cobertura, não no ranking.
4. **Filtro de seller casa pelo seller efetivo** (`buy_box_seller`, senão
   `seller`) — em `query_coletas` e no espelho do histórico.
5. **Página nova com Período/Plataformas/Marcas:** use `_page_period()` e
   `_inherit_global(...)`, nunca um date-picker próprio; keyword via
   `_keyword_multiselect(opts, key=...)`.
6. **Marca não filtra share** no Cockpit — o denominador precisa de todas.

---

## Navegação e sistema visual dos painéis (Nov/2026) 🆕

Detalhes em `docs/UX_PAINEIS.md`. O `app.py` usa `st.navigation(position="top")`
com 8 seções (Hoje, Prateleira, Buy box e sellers, Preço, Demanda, Produto,
Operação, Admin), URL própria por página e um selo de frescor no topo
(`utils/freshness.py`). As páginas antigas BuyBox Position/Share of Buy Box
viraram as visões de 🏆 Buy Box, e Top Movers/Price Anomalies as de 🚨 Alertas
(`_SUBVIEWS`). Nomes antigos resolvem por `_LEGACY_PAGES`.

**Regras duras:**
1. Página nova vai em `PAGES` **e** em exatamente uma seção de `_NAV_GROUPS`,
   com nome em português (`tests/test_ui_components.py` reprova).
2. Cor de marca/plataforma só via `utils/ui_tokens.py`. O azul `#1a56db` é da
   Midea; a interface usa o acento `#0f766e` (`config.toml` + `:root` do
   `assets/style.css`).
3. Estado vazio via `_empty_state("sem_dado" | "sem_coleta" | "fora_cobertura")`:
   silêncio não é mercado, e as três causas nunca têm a mesma cara.
4. Metodologia vai em `_como_ler(...)`, nunca entre o KPI e o gráfico.
5. Selo de frescor com livro-razão indisponível diz "não verificado", nunca
   "em dia".
6. O recorte vive na URL (`utils/url_state.py`). Filtro global novo entra em
   `encode_filters`/`decode_filters`, e valor fora das opções é descartado, nunca
   vira erro. Link em alerta só via `linha_telegram` (exige `RAC_DASHBOARD_URL`),
   sempre para um slug que existe (`tests/test_url_state.py`).
7. Controle que mexe num gráfico só vai num `@_fragment`, ainda mais em página
   atrás de um botão "Carregar".

---

## Série de preço = uma fonte (Set/2026) 🆕

**O que aconteceu (30/09/2026):** a "Tendência de Preço por Marca" mostrava a
Philco caindo de ~R$ 13 mil para ~R$ 2 mil no último dia. Não houve mercado
por trás: `query_price_evolution_data` aplicava a precedência do PriceTrack
**por (data, SKU)**, e `pricetrack_daily` não tinha 25, 26 e 29/09 — esses
dias vinham das coletas (oferta na SERP, outro mix). A linha trocava de fonte
no meio. E a série da marca misturava 9K a 60K, portátil e cassete.

**Módulo:** `utils/price_series.py` (puro, `tests/test_price_series.py`) —
`single_source_per_series`, `capacity_btu`, `fora_hiwall_mask`, legenda de
cobertura. Gráfico de série pede `query_price_evolution_data(...,
dedup_sku_day=False)` e escolhe a fonte por série; o Price Evolution monta tudo
em `_evo_build_series` (sem Streamlit, testado em
`tests/test_price_evolution_merge.py`).

**Regras duras:**
1. **Uma série = uma fonte, na janela inteira.** O PriceTrack fica com a série
   enquanto cobrir ≥ metade dos dias que a Coletas cobre; senão, a fonte com
   mais dias. A outra fonte sai de TODOS os dias da série.
2. **A outra fonte nunca tapa buraco.** Dia sem a fonte da série fica em
   branco e é listado na legenda ("Philco (PriceTrack) sem 25–26/09, 29/09").
   Marcador ● PriceTrack · ◇ Coletas em todo ponto; `Fonte` no hover.
3. **"Mais dias vence" puro não serve:** o último dia de toda janela que
   termina hoje não tem PriceTrack até o import D-1 (06:00 BRT do dia seguinte) — a regra pura
   passaria TODAS as séries para as coletas durante o dia.
4. **Preço por marca/plataforma só no mesmo BTU e só split hi-wall.** Price
   Evolution em Brand/Platform tem seletor de capacidade (padrão 12.000 BTU,
   ou "uma linha por BTU") e "só split hi-wall" ligado. Capacidade: catálogo
   pelo SKU, senão o título (`shelf_insights.extract_btu`).
5. **Delta entre janelas leva `source` na chave** (Email Digest, Price
   Anomalies): PriceTrack num dia contra coletas no outro mede a troca de
   fonte, não o preço.

6. **"vs ontem" do 📅 Daily Price Vision só na mesma fonte**
   (`_dv_delta_vs_ontem`). Até 30/09/2026 a chave omitia `Source` de
   propósito, para a célula não ficar sem seta quando o PriceTrack atrasa — e
   hoje PriceTrack × ontem Coletas virava seta falsa. Agora a célula cujo
   ontem só existe na outra fonte mostra **⇄ outra fonte** (sem delta, sem
   sumir em silêncio). O KPI **Piso geral** compara com ontem na mesma fonte
   do piso de hoje E nos marketplaces que essa fonte cobre hoje
   (`_dv_floor_prev`): com o PriceTrack faltando ontem, as coletas cobriam
   marketplaces que hoje são do PriceTrack, e o piso mediria a troca de mix.

Onde vale: 📈 Price Evolution, 📊 Market Analytics (o mapa de faixas é UMA
série), 🗂️ Ficha do Produto (uma linha por marketplace), o comparador (uma
linha por SKU) e o "vs ontem" do 📅 Daily Price Vision. `_price_data`
(Digest/Anomalies) segue com a precedência por dia — não desenha série.

---

## Banco intercambiável — a cota do Supabase estourou (Set/2026) 🆕

> **⚠️ Revertido em 22/09/2026 — leia antes de agir nesta seção.** A janela
> quente **voltou para o Supabase** (`docs/RETORNO_SUPABASE.md`), encolhida de
> 15 para **2 dias** (`RAC_HOT_WINDOW_DAYS=2`), com o resto do histórico só no
> Parquet do Drive. A Aiven descrita abaixo é hoje só o **rollback** (só volta
> a ser a fonte viva se alguém repopular `RAC_DB_DSN`) — não recebe coleta
> nova. Todo este bloco documenta a IDA (por que saiu do Supabase, como o
> adaptador funciona); ele continua válido como explicação do mecanismo
> (`utils/db.py`, reversível por credencial), mas **a seleção atual do
> backend é Supabase**, não Aiven. Em 23/09/2026 o banco estourou a cota de
> novo (1053 MB — a poda diária do Passo 8 daquele runbook ainda não estava
> agendada) e foi resetado; ver `docs/RETORNO_SUPABASE.md` §5.1 para o
> procedimento de emergência e o estado do Supabase logo depois.
>
> **29/10/2026 — estourou de novo (561 MB), e desta vez era índice, não dado.**
> `pricetrack_daily` com 2 dias (20 MB) sob 111 MB de índice; um `REINDEX
> TABLE CONCURRENTLY` em três tabelas levou o banco a 336 MB sem apagar linha.
> O estágio D agora (a) poda `seller_offer_daily`/`seller_coverage_daily` na
> retenção **própria** de 30 dias (`RAC_SELLER_RETENTION_DAYS`; era 62 até
> 07/11/2026, reduzida com o banco em 640 MB), exporta →
> confere a partição → apaga), e (b) chama a RPC `compactar_indices`
> (migração 022) ao fim. **Regra dura:** `DELETE` não devolve disco nem
> encolhe índice — toda tabela podada por DELETE entra na lista branca da
> 022. Orçamento e alavancas: `docs/RETORNO_SUPABASE.md` §5.2.
>
> **25/11/2026 — a poda roda DEPOIS da meia-noite.** O turno das 20:00
> termina ~00:40 e o estágio D rodava com `date.today()` já no dia seguinte:
> o corte andava um dia, `coletas` perdia o D-2 e `pricetrack_daily` (D-1 só
> chega de manhã) ficava **vazia** às 06:15 — o briefing na nuvem não
> regravava o Painel Comercial por SKU. Agora o corte usa o **dia
> operacional** (antes das 06:00 BRT = véspera, `history_cli._dia_operacional`)
> e, regra dura, **a poda nunca apaga o dia mais recente de uma tabela**
> (`_preserva_dia_mais_recente`).

**O que aconteceu:** em 12/09/2026 o banco passou de **1 GB** contra os 500 MB
do free tier. O Postgres seguiu saudável e gravável (`read_only=off`), mas o
**PostgREST** — a API que o `supabase-py` consome — passou a devolver **402
`exceed_db_size_quota` em tudo**, leitura e escrita. A coleta parou de gravar na
janela quente; o histórico frio em Parquet no Drive **não parou**, porque a
gravação sempre foi dupla e independente (`main.py` grava o histórico ANTES do
banco). Foi essa independência que deixou a migração ser feita sem o Supabase.

**A restrição não expira com o tempo** — ela sai quando o banco encolhe abaixo
da cota.

**Por que migrar mesmo assim:** a janela quente custa **~34 MB/dia**. Quinze
dias são **~510 MB**, e `coletas` sozinha já ocupava 482 MB com só 14 dias. Não
cabe no free tier do Supabase (0,5 GB), nem no do Neon (0,5 GB) nem no do
Prisma (0,5 GB). Cabe no da **Aiven** (1 GB), que é Postgres de verdade: as
migrações, as funções PL/pgSQL e as views valem sem edição.

**A fronteira é a credencial, não um `if`:** `RAC_DB_DSN` preenchido manda tudo
para o Postgres novo; vazio, tudo segue no Supabase. Voltar atrás é apagar a
variável.

```bash
python scripts/db_bootstrap.py --dry-run     # 26 migrações, na ordem certa
python scripts/db_bootstrap.py               # levanta o schema na base nova
python scripts/db_migrate_hot.py --referencias --dsn-origem "<DSN do Supabase>"  # PRIMEIRO
python scripts/db_migrate_hot.py --dias 15   # DEPOIS: carrega a janela quente DO PARQUET
python scripts/evacuate_pricetrack.py --confirmar-delete  # destrava a cota
```

Passo a passo completo: **`docs/MIGRACAO_AIVEN.md`**.

**`utils/db.py` — o adaptador.** Expõe a MESMA API fluente do `supabase-py`
(`.table().select().eq().execute()`, `.rpc()`) sobre psycopg2, então as **112
chamadas** espalhadas pelo projeto não mudaram. Ele **imita** o PostgREST, não o
substitui: filtro que ele não conhece levanta `UnsupportedFilterError` na
montagem, alto e claro — traduzir errado devolveria um recorte plausível e
errado, o modo de falha que este projeto mais teme.

**Regras duras do adaptador:**
1. **Fidelidade de tipo é obrigatória.** O PostgREST serializa em JSON:
   `numeric` vira **string** (precisão de dinheiro) e `date`/`timestamp` viram
   texto ISO. O psycopg2 devolveria `Decimal` e `datetime.date`. O `seller_app`
   depende explicitamente da string. Os casters de `utils/db.py` registram isso
   **por conexão**, nunca global — o `pricetrack_importer` usa psycopg2 direto e
   espera os tipos nativos.
2. **Função escalar devolve valor cru; função TABLE devolve lista.** Como o
   PostgREST. `get_cobertura_resolucao()` retorna jsonb: embrulhado numa lista,
   o consumidor em `app.py` estoura no `int()`, o `except` engole e o banner
   some sem erro nenhum.
3. **Referências ANTES das coletas; o gatilho fica LIGADO.** O Parquet NÃO
   carrega `familia_resolvida`/`sku_resolvido`/`estado_match` —
   `utils.supabase_client.map_record` não inclui essas colunas, porque quem as
   preenche é o `BEFORE INSERT` `trg_resolve_familia_coletas`, consultando
   `produtos_depara_nome`. Logo: copiar as referências primeiro
   (`db_migrate_hot.py --referencias`) e carregar as coletas com o gatilho
   ligado. Ao contrário — coletas primeiro, ou gatilho desligado — as linhas
   entram com os três campos NULOS e copiar as referências depois NÃO corrige
   linha já gravada. `db_migrate_hot.py` se recusa a carregar com o de-para
   vazio, e a carga inteira é UMA transação (ou entram os 15 dias, ou nenhum).
4. **`.not_` é uma PROPERTY, não um método.** No `postgrest-py`,
   `.not_.is_("produto", "null")` nega o filtro seguinte. Um `grep` por
   `.not_(` não acha nenhum dos 9 call sites — e sem a property cada um
   levanta `AttributeError`, engolido pelo `except` do chamador, deixando o
   seletor de produtos do dashboard **vazio sem erro nenhum**. Ao estender o
   adaptador, confira a superfície da API contra o uso real, não contra o que
   parece um método.
5. **Escrita não se repete sozinha.** A conexão é autocommit: se a rede cair
   depois que o Postgres aplicou o INSERT mas antes de a resposta voltar,
   repetir grava DUAS vezes — e `pipeline_heartbeat` não tem chave única que
   segure isso. O livro-razão que existe para denunciar execução ausente
   passaria a inventar execução repetida. Falha ao CONECTAR é sempre repetível
   (o comando nunca saiu); falha ao EXECUTAR só em leitura.
6. **Evacuar é exporta → confere → apaga.** `scripts/evacuate_pricetrack.py`
   relê o Parquet gravado e compara a contagem dia a dia; um dia que não bate
   aborta sem apagar nada. Usa `TRUNCATE`, não `DELETE`: `DELETE` marca linha
   morta e **não devolve o disco**, então a restrição continuaria de pé.

**`docs/migrations/019_schema_base_portavel.sql` — o DDL que nunca existiu.**
`coletas`, `produtos_catalogo`, `produtos_aliases`, `produtos_depara_nome`,
`rac_monitoramento` e `rac_products_magalu_shopee` foram criadas **à mão no
painel do Supabase** e nunca tiveram arquivo; as migrações 001–018 sempre
partiram do pressuposto invisível de que elas já existiam. Junto com elas
faltavam 7 funções, 3 views, a matview e os 3 gatilhos. Tudo foi extraído da
produção (`pg_get_functiondef`, `pg_get_triggerdef`, `pg_get_viewdef`) em
14/09/2026 — é a forma real, não a imaginada. O arquivo também cria os papéis
`anon`/`authenticated`/`service_role`, que são do Supabase e não do Postgres,
para que as migrações com GRANT rodem **verbatim** em qualquer fornecedor.

---

## Sell-out ML — vendas estimadas Nubimetrics (Nov/2026) 🆕

**Por quê:** a coleta mede posição, preço e buy box, mas não **volume**. A
Nubimetrics (conta Midea Brasil, plano b2b) estima a venda do Mercado Livre
por marca, seller e anúncio em ar condicionado (`MLB1646`). Página **🛒 Sell-out
ML** (seção Demanda), módulo `nubimetrics/` (README próprio).

- **Fonte:** servidor **MCP** remoto (`mcp.nubimetrics.com/mcp`, Bearer
  `NUBIMETRICS_API_KEY`), não REST e não scraping. 24 tools reais, mapeadas em
  `nubimetrics/catalog/MAPPING.md` (amostras em `catalog/samples/`).
- **ETL:** `python -m nubimetrics.run_daily` no workflow `nubimetrics_daily.yml`
  (10:43 BRT, job `gh_nubimetrics`, SEV_TOLERANTE), **fora do PC coletor**.
- **Banco:** migração `023_nubimetrics.sql` — `nubi_mercado_mensal`,
  `nubi_ranking_mensal`, `nubi_anuncios` (só a foto atual), `nubi_concorrente_diario`
  e `dim_partner_sellers`. ~10 mil linhas por ano. Histórico dos anúncios no
  Parquet (`dataset=nubimetrics`).

**Regras duras:**
1. **Nunca inventar nome de tool nem campo.** Mudou o MCP? Rode
   `python -m nubimetrics.discover` e revise o MAPPING antes de mexer no ETL.
2. **Ranking é de mês fechado.** Resposta com `period_fallback=true` não é
   gravada sob o mês pedido, porque seria o mês anterior com outro rótulo.
3. **`item_id` do explorador é hash, não MLB.** O cruzamento com as coletas é
   por marca × BTU (e título só como auditoria, com score).
4. **Segmento/BTU saem do texto** (`filters.classificar`): título primeiro e,
   se o título não traz BTU (vem truncado em 40 caracteres), o código de
   modelo (`38EZVCC12M5` → 12k, `model_regex`). Acessório/peça no início do
   título e título sem o núcleo do produto vão para "Outros". Tudo com
   `match_source`: o MCP não entrega atributo, e o painel mostra o % inferido.
5. **`nubi_anuncios` só troca pela RPC `nubi_substituir_anuncios`**
   (TRUNCATE + INSERT numa transação). DELETE incharia o banco (regra da 022),
   e lote vazio mantém a foto anterior.
6. **Lote de upsert com as mesmas chaves em toda linha.** PostgREST e
   `utils/db.py` montam o INSERT pela 1ª linha: um termo de busca no começo do
   lote zerava a receita das marcas.
7. **`nubi_user_feedback` nunca é chamada** (grava do lado da Nubimetrics), e
   amostra versionada passa por `client.mascarar` (account_id, seller_id, e-mail).
8. **Período = `analytics.Periodo` (Mês / Ano YTD / Dia).** Mercado, marcas,
   sellers e buscas são mensais: o YTD soma os meses fechados e só mostra Δ
   com a comparação **completa** (mesmos meses do ano anterior; backfill de
   25 meses). "Dia" existe só para a foto de anúncios (Parquet no Drive) e o
   concorrente acompanhado. O mensal nunca é "rateado" por dia.
9. **Série DIÁRIA só pelos exports XLSX** (aba 📅 Diário, Nov/2026): o MCP não
   serve `/company/itemreport`. `python -m nubimetrics.import_export` lê os
   templates "RAC | …" de `uploads/nubimetrics/` (fora do git), confere o fino
   (título → marca → seller) contra os agregados e o "Total geral", e falha
   alto antes de gravar. Histórico inteiro no Parquet `nubi_vendas_diarias`;
   banco só com janela (agregado 100 dias, anúncio 35 — migração 024, poda
   por DELETE ⇒ tabelas na lista branca da 022). Reimport troca o dia INTEIRO
   (RPC `nubi_substituir_diario`), nunca soma dois exports.
10. **HW Inverter = `diario.is_hw_inverter`** (título + atributos + override
   em `nubi_segment_override`). Sem o export de atributos o segmento sai ~17%
   baixo (título cortado em 40 caracteres): a aceitação marca `xfail`, não
   passa calada. `Mes` do relatório de atributos não é data de venda.

## Radar meteorológico — clima × venda (Out/2026) 🆕

**Por quê:** frio e chuva no Sul/Sudeste em outubro, meta de novembro
agressiva, e nenhum dado no projeto para separar "o mercado parou" de
"perdemos share". Ar é compra puxada por calor; a hipótese ("semana mais
quente que o normal antecipa venda") precisa de histórico, não de intuição.

- **Coleta:** `scripts/clima_collect.py` (Open-Meteo, gratuito, sem chave) no
  workflow `clima_daily.yml` (05:47 BRT, job `gh_clima`, SEV_TOLERANTE — cada
  rodada pede os últimos 10 dias, então um dia perdido se recupera sozinho).
  17 cidades (15 das 27 capitais + Campinas/Ribeirão Preto) em 5 regiões → tabela
  `clima_diario` (migração `021_clima_diario.sql`) + `data/clima/clima_diario.csv`.
- **Backfill (uma vez):** Actions → Radar Meteorológico → Run workflow com
  `backfill=true` (ERA5 desde 2016). Sem ele não há normal nem anomalia.
- **Lógica pura:** `utils/clima.py` — índice regional (média das cidades) e
  Brasil ponderado pela população das regiões (Censo 2022); **anomalia** =
  máxima − normal da mesma cidade, ±7 dias do dia do ano, só anos ANTERIORES
  (≥ 3); proxy diário de venda = avaliações novas/dia nos Mais Vendidos;
  Spearman com defasagem 0–14 dias sobre médias móveis de 7 dias; correlação
  mensal com série externa (GfK/sell-out, CSV `mes;vendas`).
- **Onde ler:** página **🌡️ Clima × Vendas** (INSIGHTS); Telegram diário;
  `python scripts/clima_collect.py --correlacao [--vendas-csv gfk.csv]`.

**Regras duras:** (1) previsão nunca vira observado (`tipo` separa; a normal só
aprende com observado); (2) correlação com < 60 pontos ou |r| < 0,3 sai como
"evidência FRACA" — hipótese, não regra; (3) sem 3 anos anteriores, sem
anomalia (NaN, nunca uma "normal" de 1 ano).

---

## Briefing/resumo diário — nunca consultar o banco de memória (Set/2026) 🆕

**O que aconteceu:** a rotina agendada que publica o briefing diário no Notion
(`painel-trade-rac-7h`, tarefa agendada fora deste repositório — Cowork
local, não uma Routine na nuvem) rodou nos dias 12, 13, 14, 15 e 17/09/2026
escrevendo SQL/consultas **de memória** contra um projeto Supabase fixo, com
um schema de `pricetrack_daily` que nunca existiu
(`marca`/`preco`/`capacidade_btu`, em vez de `brand`/`min_price`/`avg_price`/
`mode_price`/`max_price`/`title`/`sku`/`collection_date` — ver
`migrations/001_pricetrack.sql`) e uma coluna `job_id` de `pipeline_heartbeat`
grafada como `job_name`. Quando o banco migrou do Supabase para o Aiven
(ver seção acima), o projeto Supabase antigo simplesmente parou de receber
dado novo — **como esperado** — mas a rotina continuou apontando pra ele,
leu tabela morta e publicou "outage total do pipeline" três dias seguidos no
Notion. Não houve outage nenhum: 13–16/09 tiveram 31–44 mil linhas/dia em
`coletas`, coleta normal. Diagnóstico completo:
[CORREÇÃO 17/09/2026](https://app.notion.com/p/3deca794296e81519982d67a38683d9f)
na página "Briefing Diário RAC" do Notion.

**Causa raiz:** a rotina nunca passou pelo código deste repositório — nem
pelo adaptador `utils/db.py`/`utils/supabase_client._get_client()` (que já
resolve Supabase vs. Aiven pela presença de `RAC_DB_DSN`, sem `if` nenhum no
chamador), nem pelo portão de frescor `scripts/briefing_gate.py`, nem pelo
script de capacidade `scripts/pricetrack_capacity_audit.py`. Reescreveu do
zero, de memória, um schema que o próprio repositório já documenta
corretamente.

**Regra dura, para qualquer sessão (humana ou agente) que gere o briefing
diário ou "resumo de tudo que foi coletado":**

1. **Nunca escrever SQL/filtro de schema de memória.** Qualquer consulta a
   `pricetrack_daily`, `coletas` ou `pipeline_heartbeat` usa as colunas reais
   documentadas em `migrations/001_pricetrack.sql`,
   `docs/migrations/019_schema_base_portavel.sql` e
   `docs/migrations/015_pipeline_heartbeat.sql` — ou melhor, chama o script
   que já resolve isso (`briefing_gate.py`, `pricetrack_capacity_audit.py`,
   `pipeline_watch.py`) em vez de reconstruir a query.
2. **Nunca fixar host/projeto de banco no texto da tarefa.** O destino é
   sempre resolvido em runtime por `utils/db.py` (variável `RAC_DB_DSN`
   presente → Aiven; ausente → Supabase) — uma tarefa agendada que hardcoda
   uma URL de projeto sobrevive à migração seguinte do jeito errado: parada
   silenciosa lida como "sem dado".
3. **`pipeline_heartbeat` usa `job_id`, nunca `job_name`.**
4. **`pricetrack_daily` não tem coluna de capacidade/BTU.** 9K/12K só existe
   DERIVADO, casando `sku`+`title` contra `pricetrack_dashboard/peer.py` —
   use `scripts/pricetrack_capacity_audit.py`, nunca `LIKE '%9000%'` no
   `title` (texto livre do anúncio, não confiável) nem suponha que "zero
   linha" seja lacuna de coleta sem rodar esse script primeiro.
5. **Ambiente sem MCP Postgres/Aiven configurado (Cowork, tarefa agendada
   fora do Claude Code local) não publica diagnóstico de outage** — reporta
   o bloqueio ("sem conector, não dá pra verificar") e para. Um "sem dado"
   fabricado por não conseguir consultar a fonte certa é pior que admitir
   que não deu para checar.

**Onde a rotina roda agora (18/09/2026):** o Cowork/claude.ai não tem, e hoje
não pode ter, um conector MCP Postgres genérico — só serviços com conector
OAuth publicado no diretório (Supabase, Neon, etc.), e o Aiven não é um
deles. Por isso o briefing diário foi movido para rodar **localmente**, no
PC coletor, via Claude Code CLI headless (`claude -p`), com um conector
`postgres` local — que desde 23/09/2026 aponta para o **Session Pooler do
Supabase** (read-only), não mais para a Aiven (ver o rodapé deste arquivo). Setup completo (conectores, GitHub
Pages do painel, tarefa do Task Scheduler) em
`docs/BRIEFING_LOCAL_SETUP.md`; o prompt versionado é
`docs/briefing_diario_prompt.md`; o disparo agendado é
`scripts/run_briefing_diario.bat` + `scripts/setup_briefing_scheduler.ps1`
(tarefa `RAC_Briefing_0700`, 07:00 BRT). O painel deixou de ser um Artifact
da claude.ai (essa ferramenta não existe no Claude Code CLI) e passou a ser
uma página estática em `docs/painel/index.html`, publicada via GitHub Pages
a cada push do próprio briefing.

---

## Skill compartilhável de coleta — `coleta-ar-condicionado-br` (Nov/2026) 🆕

`.claude/skills/coleta-ar-condicionado-br/` é uma skill do Claude Code para
**terceiros** (dealers/sellers) montarem a própria coleta: `SKILL.md`,
`references/` (navegador local, marketplaces, regras de dado, agendamento) e um
kit Python **autocontido** em `kit/` (Chrome comum + perfil dedicado + CDP,
diagnóstico de bloqueio por evidência, extração estrutural, buy box no PDP,
CSV + cobertura). Compartilhar = copiar a pasta para `~/.claude/skills/`.
Licença **MIT** (`LICENSE` na pasta da skill) — vale só para a skill, não para
o resto do repositório.

**Regras duras:**
1. **O kit não importa nada do repo** (`config`, `utils`, `scrapers`) e não
   carrega segredo, credencial nem o de-para de sellers
   (`SELLER_GROUPS`) — `tests/test_skill_coleta_kit.py` reprova.
2. **`kit/rac_kit/offer_kind.py` e `offer_identity.py` são cópia fiel** de
   `utils/`. Mexeu na origem, copie de novo (o teste compara byte a byte).
   `texto.py` é paridade de comportamento com `utils/text.py`,
   `utils/brands.py`, `utils/shelf_insights.py` (`extract_btu`) e
   `config.BRANDS`, cobrada por teste nos casos comuns. Três diferenças são
   deliberadas: o turno é só pelo relógio (sem `RAC_TURNO`), `R$ 0.0` não é
   preço e `120.000 BTUs` não vira 20.000 — os dois últimos são defeitos que
   seguem abertos na origem.
3. **Dentro deste repo, a coleta de produção segue nos `scrapers/`.** O kit é
   um derivado enxuto e genérico; não substitui os scrapers por plataforma.
4. Só foi validado com HTML sintético e um site local — **não contra os
   marketplaces reais** (a nuvem é IP de datacenter). A 1ª validação de campo
   é no PC coletor.

---

## Table of Contents

1. [Session Start Protocol](#session-start-protocol)
2. [Coding Standards and Preferences](#coding-standards-and-preferences)
3. [Project Architecture Overview](#project-architecture-overview)
4. [Git Workflow Rules](#git-workflow-rules)
5. [Testing Requirements](#testing-requirements)
6. [Documentation Standards](#documentation-standards)
7. [Deployment & Infrastructure](#deployment--infrastructure)
8. [Quick Reference](#quick-reference)

---

## Session Start Protocol

**MANDATORY** — Load these 4 files at session start (~35k tokens — CLAUDE.md alone is ~25k):

```markdown
1. CLAUDE.md                          ← This file
2. .claude/COMMON_MISTAKES.md         ⚠️ CRITICAL — 26 anti-patterns que já quebraram produção
3. .claude/QUICK_START.md             ← Essential commands & workflows
4. .claude/ARCHITECTURE_MAP.md        ← File locations & data flow
```

**Then load task-specific docs** (~500-1,500 tokens):
- See `docs/INDEX.md` for navigation by task type

**NEVER auto-load:**
- `.claude/completions/**` — Only on explicit request
- `.claude/sessions/**` — Only on explicit request
- `docs/archive/**` — Historical docs only when needed

---

## Coding Standards and Preferences

### Python Style Guide

**Target:** Python 3.10+ with strict type hints

```python
# ✅ Good — Explicit types, docstrings, proper naming
from typing import List, Dict, Optional
from loguru import logger

def parse_price_brazil(raw_text: Optional[str]) -> Optional[float]:
    """
    Parser robusto de preço brasileiro com regex.
    
    Args:
        raw_text: String bruta do HTML (ex: "R$ 1.994,91")
    
    Returns:
        Float parseado ou None se inválido
    
    Raises:
        ValueError: Se formato não reconhecido
    """
    if not raw_text:
        return None
    # Implementation...
```

```python
# ❌ Bad — No types, vague names, missing docs
def parse_price(t):
    if not t:
        return None
    # What format? What exceptions?
```

### Naming Conventions

| Type | Convention | Example |
|------|-----------|---------|
| Variables | snake_case | `user_profile`, `price_list` |
| Functions | snake_case | `calculate_total()`, `extract_brand()` |
| Classes | PascalCase | `BaseScraper`, `DealerScraper` |
| Constants | UPPER_SNAKE_CASE | `MAX_PAGES`, `USER_AGENTS` |
| Private methods | Leading underscore | `_launch()`, `_parse_results()` |

### Function Design Principles

**Rule of 3:** Maximum 3 parameters. Use dataclasses or dicts for more.

```python
# ✅ Good — Using dataclass for complex options
from dataclasses import dataclass

@dataclass
class ScraperConfig:
    headless: bool = True
    page_limit: int = 3
    priority_filter: Optional[List[str]] = None

async def run_scraper(config: ScraperConfig) -> List[Dict]:
    pass
```

```python
# ❌ Bad — Too many parameters
async def run_scraper(headless, page_limit, priority_filter, 
                      output_dir, log_level, retry_attempts, 
                      timeout, user_agent):
    pass
```

### Error Handling Strategy

```python
# ✅ Good — Specific exceptions with context
class ScraperBlockedException(Exception):
    """Raised when anti-bot detection blocks the scraper."""
    pass

try:
    results = await scraper.search(keyword)
except ScraperBlockedException as e:
    logger.warning(f"Blocked by {scraper.platform_name}: {e}")
    return []
except TimeoutError as e:
    logger.error(f"Timeout searching '{keyword}': {e}")
    raise
```

```python
# ❌ Bad — Bare except, no context
try:
    results = await scraper.search(keyword)
except:
    print("Error")
    return []
```

### Logging Standards

**Use Loguru exclusively** — No print statements in production code.

```python
from loguru import logger

# ✅ Good — Structured logging with levels
logger.info(f"Starting collection for {platform} ({len(keywords)} keywords)")
logger.debug(f"Parsed {len(items)} items from page {page}")
logger.warning(f"CAPTCHA detected on {dealer_name}")
logger.error(f"Failed to upload to Supabase: {error}")
logger.success(f"CSV exported: {csv_path}")
```

### Anti-Patterns to Avoid

See `.claude/COMMON_MISTAKES.md` for critical examples:

1. **VTEX Price Extraction** — Never rely only on CSS selectors; use 5-level fallback
2. **Google Shopping Titles** — Never use aria-label; use leaf-div strategy
3. **Magalu CAPTCHA** — Never skip browser rotation; rotate every 15 keywords
4. **Price Parsing** — Always handle non-breaking space (`\xa0`) explicitly
5. **Deduplication** — Never include position in dedup key for carousel products

---

## Project Architecture Overview

### Directory Structure

```
rac-position-tracker/
├── config.py                    # Central configuration: keywords, platforms, brands
├── main.py                      # CLI entry point, orchestration, CSV export
├── app.py                       # Streamlit dashboard (home = 🏠 Cockpit do Trade; nav no topo, 8 seções — docs/UX_PAINEIS.md)
├── diagnostico.py               # Debug utilities
├── requirements.txt             # Python dependencies
│
├── magalu_shopee/               # Sub-projeto Node.js/TS — Magalu & Shopee (Puppeteer)
│   └── src/index.ts             # Entry point: ts-node src/index.ts --platforms magalu
│
├── bestsellers/                 # 🆕 Módulo de Mais Vendidos (rankings por plataforma)
│   ├── __init__.py              # Orquestração CLI
│   ├── base.py                  # BaseBestsellerSource ABC
│   ├── config.py                # SOURCES (+ referencia) + COLETA (dealers VTEX/HTML)
│   ├── models.py                # Dataclasses (Bestseller, Metric, Report)
│   ├── metrics.py               # KPIs (rank delta, share top 10, etc.)
│   ├── report.py                # Renderização HTML + Telegram
│   ├── storage.py               # Supabase + JSON persistence
│   ├── validate.py              # Portões (ordenação referência-aware, anti-spam)
│   ├── importer_xlsx.py         # Backfill via XLSX
│   └── sources/                 # Scrapers por plataforma
│       ├── amazon.py, casas_bahia.py, leroy_merlin.py
│       ├── magalu.py, mercado_livre.py, shopee.py
│       ├── vtex_generic.py      # 🆕 coletor VTEX genérico (dealers, dirigido por COLETA)
│       └── html_generic.py      # 🆕 coletor HTML/JSON-LD genérico (dealers não-VTEX)
│
├── seller_app/                  # 🆕 Track Position Seller — painel do lojista (app separado, só-leitura)
│   ├── app.py                   # Streamlit: seletor de seller + 5 abas de insight
│   ├── README.md                # Rodar local + publicar no Streamlit Community Cloud
│   └── requirements.txt         # Subset mínimo (streamlit, supabase, pandas)
│
├── scrapers/
│   ├── __init__.py
│   ├── base.py                  # BaseScraper ABC (Playwright lifecycle, stealth)
│   ├── local_browser.py         # 🆕 LocalBrowser singleton + auto-recovery + CDP
│   ├── playwright_runtime.py    # 🆕 PlaywrightRuntime (sync, singleton)
│   ├── mercado_livre.py         # MLScraper (browser + fallback)
│   ├── amazon.py                # AmazonScraper (+ PDP sellers cache)
│   ├── google_shopping.py       # GoogleShoppingScraper
│   ├── leroy_merlin.py          # LeroyMerlinScraper (Algolia API)
│   ├── magalu.py                # MagaluScraper (LocalBrowser + curl_cffi fallback)
│   ├── casas_bahia.py           # CasasBahiaScraper (VTEX IS)
│   ├── shopee.py                # ShopeeScraper (API v4 + sessão)
│   ├── dealers.py               # DealerScraper + DEALER_CONFIGS (33 ativos, 3 on_hold)
│   └── fast_shop.py             # ⏸️ PerimeterX
│
├── utils/
│   ├── text.py                  # parse_price, parse_rating, now_brt(), normalize
│   ├── brands.py                # extract_brand() regex matching
│   ├── session_grabber.py       # Auth session capture
│   ├── supabase_client.py       # Upload, cleanup, maintenance
│   ├── amazon_sellers.py        # 🆕 Cache de sellers Amazon (PDP)
│   ├── seller_names.py          # 🆕 De-para canônico de seller (buy box)
│   ├── keyword_taxonomy.py      # 🆕 Tipo de busca: genérica / marca própria / concorrente / dealer
│   ├── shelf_insights.py        # 🆕 Métricas puras do Cockpit do Trade (share, buy box, alertas)
│   ├── ui_tokens.py             # 🆕 Cor única por marca/plataforma + acento da interface
│   ├── freshness.py             # 🆕 Selo de frescor (heartbeat × contrato) no topo das páginas
│   ├── price_series.py          # 🆕 Série de preço = uma fonte (PT × coletas) + recorte BTU/hi-wall
│   ├── run_sidecar.py           # 🆕 run_id viaja com o CSV (fim da gravação dupla)
│   ├── offer_identity.py        # offer_key versionada + ids de marketplace
│   ├── offer_kind.py            # UNIDADE / ACESSORIO / PARCIAL / MULTIPLO / COM_INSTALACAO
│   ├── pipeline_registry.py     # Contrato de execução (JOBS: quem roda, quando, dono de quê)
│   ├── heartbeat.py             # Batida de ponto no livro-razão (pipeline_heartbeat)
│   ├── volume_drop.py           # Plataforma DEGRADADA (queda brusca de volume)
│   ├── db.py                    # Adaptador supabase-py ↔ psycopg2 (RAC_DB_DSN)
│   ├── history/                 # Histórico frio em Parquet (Drive/disco)
│   ├── admin_automation.py      # Motor da automação ADMIN (zero interação)
│   └── n8n_notify.py            # Telegram notifications (API direta)
│
├── scripts/
│   ├── run_local_scheduled.bat  # Estágio A da tarefa agendada: git pull → estágio B
│   ├── local_scheduled_collect.bat  # Estágios B (coleta), C (seller fact), D (poda, noite)
│   ├── collect_local_authenticated.bat  # main.py com as plataformas do PC (sem Amazon)
│   ├── setup_local_scheduler.ps1 / check_local_scheduler.ps1  # Task Scheduler + diagnóstico
│   ├── setup_local_profile.py   # Login nos sites no perfil Chrome dedicado
│   ├── collect_bestsellers.py/.bat  # Mais Vendidos
│   ├── pipeline_watch.py / briefing_gate.py / pipeline_heal.py  # Supervisão
│   ├── pricetrack_api_import.py # Import PriceTrack D-1 (+ --gaps-only)
│   ├── history_cli.py           # Histórico frio: stats / import-csv / tier / export
│   ├── build_seller_offer_daily.py  # 🆕 Materializa seller_offer_daily (Track Position Seller)
│   ├── admin_auto.py            # CLI da automação ADMIN (cron/debug)
│   ├── fix_turno.py             # Database cleanup utilities
│   └── oracle_setup.sh, collect_*_linux.sh  # ⏸️ VM Oracle (standby, não coleta)
│
├── n8n/
│   └── rac_coleta_monitor.json  # N8N workflow (Webhook → Telegram)
│
├── pricetrack_api/              # Cliente tipado da API PriceTrack
├── pricetrack_importer/         # Importador md/xlsx do PriceTrack
├── pricetrack_dashboard/        # Dashboard de preço 9K/12K por tier (peer.py)
│
├── .github/workflows/
│   ├── tests.yml                # pytest em todo PR + push em main
│   ├── collect_amazon_sellers.yml  # 🆕 Amazon-only, 3 turnos, PDP → buy box → seller_app
│   ├── pricetrack_daily.yml     # Import PriceTrack D-1 (00:01/04:20/05:20 BRT)
│   ├── pipeline_guard.yml       # Supervisor de execução (06:35/12:35/22:35 BRT)
│   ├── watchdog.yml             # Validação de dado: véspera no cron (02:17 BRT); manual = hoje ou data informada
│   ├── clima_daily.yml          # 🆕 Radar meteorológico (05:47 BRT) → clima_diario
│   ├── nubimetrics_daily.yml    # 🆕 Sell-out ML (10:43 BRT) → nubi_* (Nubimetrics MCP)
│   └── collect.yml              # Backup de coleta (manual dispatch only)
│
├── .claude/                     # AI assistant documentation
│   ├── COMMON_MISTAKES.md
│   ├── skills/coleta-ar-condicionado-br/  # 🆕 skill compartilhável (kit autocontido p/ dealers)
│   ├── QUICK_START.md
│   ├── ARCHITECTURE_MAP.md
│   └── templates/
│
├── docs/                        # Technical documentation
│   ├── INDEX.md                 # Navigation by task
│   ├── QUICK_REFERENCE.md
│   ├── DASHBOARD_FILTERS.md
│   ├── TRACK_POSITION_SELLER.md # 🆕 Arquitetura/estratégia do spin-off seller_app
│   └── learnings/
│       ├── scraping-patterns.md
│       ├── anti-bot-strategies.md
│       ├── dealer-configs.md
│       └── testing-debugging.md
│
├── output/                      # Generated CSVs
├── logs/                        # Loguru logs + debug HTML dumps
└── .env                         # Environment variables (gitignored)
```

### Data Flow Architecture

```
config.py (keywords, platforms, brands)
    ↓
main.py (argparse → resolve platforms → loop)
    ↓
_run_scraper(scraper_cls, keywords_map, page_limit)
    ↓
with Scraper(headless) as s:      ← BaseScraper.__enter__ → _launch()
    for keyword in keywords:
        s.search(keyword, ...)    ← platform-specific implementation
            ↓
            _page.goto(url)
            _wait_for_products()
            _human_scroll()
            ↓
            _parse_results(html)  ← CSS / API / JSON-LD extraction
            ↓
            _build_record(...)    ← Normalize, extract_brand, parse_price
    ↓
all_records → DataFrame → CSV (output/) → Supabase → Telegram notification
```

### Layer Responsibilities

```python
# Controller Layer (main.py) — CLI handling, orchestration
def main():
    parser = argparse.ArgumentParser()
    args = parser.parse_args()
    records = _run_scraper(DealerScraper, keywords, pages)
    export_to_csv(records)
    upload_to_supabase(records)
    send_telegram_notification(summary)

# Service Layer (scrapers/*.py) — Scraping business logic
class DealerScraper(BaseScraper):
    def search(self, keyword: str, page_limit: int) -> List[Dict]:
        for page in range(1, page_limit + 1):
            html = self._fetch_page(keyword, page)
            items = self._parse_results_dom(html)
            prices = self._extract_jsonld_prices(html)
            return self._deduplicate(items)

# Repository Layer (utils/supabase_client.py) — Data persistence
def upload_to_supabase(records: List[Dict]) -> bool:
    client = create_client(SUPABASE_URL, SUPABASE_KEY)
    return client.table("monitoramento").insert(records).execute()

# Utility Layer (utils/*.py) — Pure functions, helpers
def parse_price_brazil(raw: str) -> Optional[float]:
    # Regex parsing logic
    pass
```

### Key Configuration Points

| Need to Change | File | Location |
|---------------|------|----------|
| Keywords | `config.py` | `KEYWORDS_LIST` |
| Active Platforms | `config.py` | `ACTIVE_PLATFORMS` |
| Brand List | `config.py` | `BRANDS` |
| Dealer URLs/Selectors | `scrapers/dealers.py` | `DEALER_CONFIGS` |
| Price Parsing | `utils/text.py` | `parse_price_brazil()` |
| Brand Detection | `utils/brands.py` | `extract_brand()` |
| CSV Columns | `main.py` | `COLUMN_ORDER` |
| User-Agents | `config.py` | `USER_AGENTS` |
| Stealth JS | `scrapers/base.py` | `_STEALTH_JS` |
| Delays/Timeouts | `config.py` | `MIN_DELAY`, `MAX_DELAY`, `PAGE_TIMEOUT` |

---

## Git Workflow Rules

### Branch Strategy

```
main ─────────────────────────────────────► (Production)
  ├─ feature/add-dealer-zenir
  ├─ bugfix/magalu-nm-selectors
  ├─ hotfix/supabase-upload-timeout
  └─ chore/update-dependencies-april-2026
```

### Branch Naming Convention

| Prefix | Purpose | Example |
|--------|---------|---------|
| `feature/` | New features or scrapers | `feature/add-carrefour-scraper` |
| `bugfix/` | Bug fixes | `bugfix/google-shopping-title-concat` |
| `hotfix/` | Critical production fixes | `hotfix/price-parser-x10-bug` |
| `chore/` | Maintenance, deps, configs | `chore/bump-playwright-1.50` |
| `docs/` | Documentation updates | `docs/add-dealer-config-guide` |

### Commit Message Format

**Use Conventional Commits:**

```
<type>(<scope>): <subject>

<body (optional)>

<footer (optional)>
```

**Types:**
- `feat`: New feature
- `fix`: Bug fix
- `refactor`: Code restructuring (no behavior change)
- `docs`: Documentation changes
- `test`: Adding/updating tests
- `chore`: Build/config/maintenance

**Examples:**

```bash
# ✅ Good commits
feat(dealers): add Zenir and CenterKennedy dealers
fix(magalu): update nm-* selectors after redesign
fix(utils): handle non-breaking space in parse_price
refactor(scrapers): extract common JSON-LD logic to base class
docs(readme): clarify Supabase service_role key requirement
test(dealers): add unit tests for VTEX price extraction
chore(deps): bump playwright from 1.49 to 1.50

# ❌ Bad commits
update code
fix stuff
minor changes
wip
```

### Pull Request Guidelines

**PR Title:** Follow conventional commit format  
**PR review state:** Sempre abrir/deixar PRs como **ready for review** (não draft).
Preferência do mantenedor (Jun/2026) — vale para todas as sessões.  
**PR Description Template:**

```markdown
## Changes
- Brief description of what changed

## Why
- Reason for the change (bug, feature, improvement)

## Testing
- [ ] Tested locally with --no-headless
- [ ] Verified CSV output columns
- [ ] Checked logs for errors

## Screenshots/Logs (if applicable)
```

### Pre-commit Checklist

```bash
# Before committing:
✅ Code runs without errors: python main.py --platforms ml --pages 1
✅ No print statements (use logger)
✅ Type hints added for new functions
✅ Docstrings for public functions
✅ Logs tested at appropriate levels
```

---

## Testing Requirements

### CI — a suíte roda em todo PR (Ago/2026) 🆕

`.github/workflows/tests.yml` roda `pytest tests/ pricetrack_api/tests
pricetrack_importer/tests pricetrack_dashboard/tests -q` em **todo Pull Request** e em todo push para
`main` (~1 min, Python 3.11, sem secret — a suíte é hermética e os testes de
integração se auto-pulam sem `SUPABASE_URL`). Antes disso nenhum workflow
rodava em PR: `collect`, `pricetrack_daily` e `watchdog` são cron ou dispatch
manual. Foi essa lacuna que deixou entrar em `main` um `_parse` duplicado na
Amazon e um índice Algolia sombreado na Leroy (PRs #322/#323).

Os browsers do Playwright ficam **fora** do job de propósito — nenhum teste
abre browser, e `playwright install` somaria minutos a uma suíte de 1 min.

### Cobertura Atual (validada em 24/10/2026)

**2.505 testes passando + 62 pulados** (~75 s), incluindo:
- 60+ novos testes de bestsellers (parsers, metrics, pipeline, validate)
- 40+ testes de browser local (LocalBrowser, PlaywrightRuntime, fallback chain)
- 20+ testes de Amazon sellers (cache, PDP)
- Testes de watchdog channels (Telegram alert routing)
- Testes de orçamento PriceTrack

Rodando: `pytest tests/ pricetrack_api/tests pricetrack_importer/tests pricetrack_dashboard/tests -q`

### Testing Pyramid

```
        /\
       /  \      E2E Tests (10%)
      /----\     Full collection runs, Oracle VM validation
     /      \    
    /--------\   Integration Tests (20%)
   /          \  Supabase upload, Telegram notifications
  /------------\ 
 /              \ Unit Tests (70%)
/________________\ parse_price, extract_brand, JSON-LD matching
```

### Unit Test Examples

```python
# tests/test_price_parser.py
import pytest
from utils.text import parse_price_brazil

class TestParsePriceBrazil:
    def test_standard_format(self):
        assert parse_price_brazil("R$ 1.994,91") == 1994.91
    
    def test_no_space(self):
        assert parse_price_brazil("R$1.709,91") == 1709.91
    
    def test_non_breaking_space(self):
        assert parse_price_brazil("R$\xa02.184,05") == 2184.05
    
    def test_python_float_notation(self):
        assert parse_price_brazil("R$ 1829.0") == 1829.0
    
    def test_empty_string(self):
        assert parse_price_brazil("") is None
    
    def test_none_input(self):
        assert parse_price_brazil(None) is None
```

```python
# tests/test_brand_extraction.py
import pytest
from utils.brands import extract_brand

class TestExtractBrand:
    def test_exact_match(self):
        assert extract_brand("Ar Condicionado Midea 12000 BTUs") == "Midea"
    
    def test_word_boundary(self):
        # Should NOT match "Carrier" inside "portacarrier"
        assert extract_brand("Porta-carrier para ar condicionado") == "Desconhecida"
    
    def test_multiple_brands_first_wins(self):
        # BRANDS order matters: specific before general
        assert extract_brand("Springer Midea AI Ecomaster") == "Springer Midea"
```

### Integration Test Examples

```python
# tests/integration/test_supabase_upload.py
import pytest
from utils.supabase_client import upload_to_supabase

@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("SUPABASE_URL"), reason="No Supabase credentials")
class TestSupabaseUpload:
    def test_upload_success(self):
        records = [{
            "Data": "2026-04-29",
            "Plataforma": "Mercado Livre",
            "Preço (R$)": 1994.91,
            # ... other required fields
        }]
        result = upload_to_supabase(records)
        assert result is True
    
    def test_upload_invalid_schema(self):
        records = [{"invalid_field": "value"}]
        with pytest.raises(Exception):
            upload_to_supabase(records)
```

### Manual Testing Workflows

**Before deploying any scraper change:**

```bash
# 1. Run with visible browser for visual confirmation
python main.py --platforms dealers --pages 1 --no-headless

# 2. Check debug HTML for zero-product dealers
ls -la logs/dealer_debug_*.html

# 3. Validate CSV output
head -5 output/rac_monitoramento_*.csv

# 4. Check logs for errors/warnings
grep -E "(ERROR|WARNING)" logs/bot_*.log | tail -20
```

### Test Data Requirements

- Minimum 3 keywords per category
- At least 1 dealer from each platform type (VTEX, WooCommerce, custom)
- Edge cases: empty prices, missing ratings, special characters

---

## Documentation Standards

### README Requirements

Every repository must have a README.md with:

```markdown
# Project Name
Brief description (1-2 sentences)

**Status:** ✅ Production | 🧪 Beta | ⏸️ Stand-by

## Features
- Feature 1
- Feature 2

## Quick Start
```bash
# Installation
pip install -r requirements.txt

# Basic usage
python main.py
```

## Configuration
Required environment variables in `.env`:
- `VAR_NAME`: Description

## Output Format
Description of generated files and their structure.

## Troubleshooting
Common issues and solutions.
```

### JSDoc/Docstring Standard

```python
def function_name(param1: Type, param2: Type) -> ReturnType:
    """
    One-line summary.
    
    Extended description if needed (multiple lines).
    
    Args:
        param1: Description of param1
        param2: Description of param2
    
    Returns:
        Description of return value
    
    Raises:
        ExceptionType: When this exception is raised
    
    Example:
        >>> function_name("value", 42)
        expected_result
    
    Note:
        Any additional notes or warnings
    """
```

### Documentation Updates

**When to update docs:**
- Adding/removing platforms → Update README platform table
- Changing CSV columns → Update README + docs/QUICK_REFERENCE.md
- New anti-bot pattern → Update docs/learnings/anti-bot-strategies.md
- Breaking changes → Update CLAUDE.md + .claude/COMMON_MISTAKES.md

---

## Deployment & Infrastructure

### Oracle Cloud VM Setup — ⏸️ standby

> **Estado atual (Out/2026):** a VM **não coleta** nada e não tem job no
> `pipeline_registry.py`. O PC coletor é o dono de oferta/posição e o GitHub
> Actions cuida de Amazon, PriceTrack e supervisão. As instruções abaixo ficam
> só para religar a VM em caso de necessidade.

**VM Specs:** Standard.E2.1.Micro (1 GB RAM, ARM64)  
**Location:** Brazil East (São Paulo)  
**Swap:** 2 GB (critical for avoiding OOM)

```bash
# SSH into VM
ssh -i ~/.ssh/oracle_key ubuntu@<vm-public-ip>

# Check swap status
free -h
sudo swapon --show

# Monitor cron execution
tail -f /var/log/syslog | grep CRON

# View bot logs
cd ~/rac-position-tracker
tail -f logs/bot_*.log
```

### Cron Schedule (BRT) — legado, desligado

| Script | Time (BRT) | Platforms | Priority | Pages |
|--------|-----------|-----------|----------|-------|
| `collect_manha_linux.sh` | 10:00 | All | alta + media | 2 |
| `collect_noite_linux.sh` | 21:00 | All | alta | 1 |

### Environment Variables

**.env (local and VM):**

```env
# Supabase (required)
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_KEY=your_service_role_key

# Anthropic (optional — Automação Admin LLM layer)
ANTHROPIC_API_KEY=sk-ant-...

# Analyst name for reports
ANALYST_NAME="Bot Automático Python"

# Telegram Notifications
TELEGRAM_BOT_TOKEN=7730291785:AAF...
N8N_TELEGRAM_CHAT_ID=123456789

# Optional N8N webhook
N8N_WEBHOOK_URL=http://localhost:5678/webhook/coleta

# PriceTrack (import diário)
PRICETRACK_API_KEY=...

# Histórico frio (Drive) — gerado por scripts/gdrive_setup.py
GDRIVE_CLIENT_ID=...
GDRIVE_CLIENT_SECRET=...
GDRIVE_REFRESH_TOKEN=...
GDRIVE_FOLDER_ID=...

# Janela quente do Supabase (padrão 2) e backend alternativo (vazio = Supabase)
RAC_HOT_WINDOW_DAYS=2
# Retenção própria do fato do seller_app no banco (padrão 30, piso 16)
RAC_SELLER_RETENTION_DAYS=30
RAC_DB_DSN=

# Chrome real logado via CDP no PC coletor
RAC_LOCAL_CHROME=1

# Mercado Livre — API oficial (fallback automático quando a SERP leva gate)
ML_APP_ID=...
ML_APP_SECRET=...

# Mercado Livre — login do perfil Chrome dedicado: `setup_local_profile.py
# --site mercadolivre --auto` E o relogin automático do turno quando a sessão
# expira (Nov/2026; `RAC_ML_AUTO_RELOGIN=0` desliga). Sem elas, relogar à mão.
ML_EMAIL=...
ML_PASSWORD=...
```

### GitHub Actions (Manual Backup)

Workflow: `.github/workflows/collect.yml`

**Trigger:** Manual dispatch only (no cron)  
**Purpose:** Backup when the PC collector is unavailable, testing

```yaml
# Usage: GitHub → Actions → RAC Price Collection → Run workflow
inputs:
  platforms: 'ml amazon google_shopping leroy dealers'
  pages: '2'
  priority: ''  # empty = all priorities
```

---

## Quick Reference

### Essential Commands

```bash
# Activate virtual environment
source venv/bin/activate  # Linux/Mac
venv\Scripts\activate     # Windows

# Install dependencies
pip install -r requirements.txt
python -m playwright install chromium

# Run collection
python main.py                                    # Demo (ML, 1 keyword)
python main.py --platforms dealers --pages 2      # All dealers
python main.py --platforms all --pages 1          # Registry inteiro exceto ml_api (ignora ACTIVE_PLATFORMS)
python main.py --no-headless --platforms ml       # Visible browser (debug)

# Bestsellers (Mais Vendidos) — rankings diário/semanal/mensal
python scripts/collect_bestsellers.py              # Coleta do dia + relatório Telegram
python scripts/collect_bestsellers.py --relatorio semanal  # Evolução da semana
python scripts/collect_bestsellers.py --relatorio mensal --ultimos 6  # Últimos 6 meses
python scripts/collect_bestsellers.py --relatorio radar --notificar  # Quem está subindo (7d × 28d)
python scripts/collect_bestsellers.py --importar-xlsx ./uploads --data 2026-08-10  # Backfill histórico

# Dashboard (interno, indústria)
streamlit run app.py

# Track Position Seller — painel do lojista (app separado, seller_app/)
python scripts/build_seller_offer_daily.py         # materializa seller_offer_daily (requer service_role)
python scripts/build_seller_offer_daily.py --desde 2026-08-28
streamlit run seller_app/app.py

# Supervisão de EXECUÇÃO — quem prometeu rodar e não rodou (docs/MAPA_COLETAS.md)
python scripts/pipeline_watch.py                  # varredura + alerta acionável
python scripts/pipeline_watch.py --no-notify --json logs/pipeline_status.json
python scripts/briefing_gate.py                   # portão de frescor do briefing das 07:00
python scripts/briefing_gate.py --json --curar    # verifica e reimporta o que faltar
python scripts/pipeline_heal.py --dry-run         # contenção: o que seria curado

# Briefing diário completo v2 (Supabase via Session Pooler + Notion + painel) — roda LOCAL, ver docs/BRIEFING_LOCAL_SETUP.md
scripts\run_briefing_diario.bat                            # dispara na mão (mesmo comando da tarefa agendada)
PowerShell -ExecutionPolicy Bypass -File scripts\setup_briefing_scheduler.ps1   # agenda RAC_Briefing_0700 (07:00 BRT)

# Validação diária de DADO — relatório PASS/FAIL por plataforma no Telegram
python scripts/daily_status_check.py              # Hoje, ambos turnos
python scripts/daily_status_check.py --turno Abertura
python scripts/daily_status_check.py --data 2026-05-14 --no-notify

# Automação ADMIN — limpeza, normalização e de-para SEM interação humana.
# Roda sozinha pós-coleta (main.py) e por auto-run no dashboard (🤖 Automação);
# CLI para cron/debug:
python scripts/admin_auto.py                      # incremental (watermark)
python scripts/admin_auto.py --dry-run            # simula, não grava nada
python scripts/admin_auto.py --full               # varre o histórico inteiro

# Database maintenance
python scripts/fix_turno.py --confirm             # Fix inverted turno
python utils/supabase_client.py                   # Run cleanup functions

# PC coletor Windows — catch-up de repo + dependências + Drive (um comando)
scripts\sync_windows.bat
scripts\ensure_deps.bat --force                   # só as dependências (venv)
python scripts/gdrive_setup.py --check            # histórico/CSV vão ao Drive?
python scripts/history_cli.py import-csv output/rac_monitoramento_*.csv --mirror
```

### Platform Status (foco buy box/seller)

> Set/2026: dealers de volta ao foco (coletados localmente). Coleta no PC
> coletor, 3 turnos (8h/14h/20h), exceto Amazon (GitHub Actions). Preço é secundário.

| Platform | Status | Notes |
|----------|--------|-------|
| Mercado Livre | ✅ | Buy box + Loja Oficial; browser (default) ou `MLAPIScraper` (API oficial, requer `ML_APP_ID`/`ML_APP_SECRET` — usado **automaticamente** como fallback quando a keyword leva login gate). Gate: detecção é **evidência primeiro** (card na página vence a string); persistiu → HTML em `logs/ml_gate_*.html` e roteiro no log. Antídoto: `python scripts/setup_local_profile.py --site mercadolivre`. **Gate em série (Out/2026, incidente 09–14/10: 0–136 linhas/turno contra ~5.000):** navegação com Referer (home → pág. 1, SERP anterior → pág. 2); **FREIO** após 4 páginas gateadas seguidas, com as keywords adiadas para a **repescagem** no fim do turno (`main.py`, turno cravado no do início, esfriamento configurável em `RAC_RETRY_COOLDOWN_MIN`, padrão 30 min, `0` desliga; `RAC_RETRY_PASS=0` desliga); o reset de identidade **não** apaga cookies do perfil persistente do Chrome local; API oficial com 401/403 desliga na hora (sem retry). O motivo vai para o livro-razão (`detail` do heartbeat: `ML: 2/40 kw ok, 38 gate [...], API: ..., sessão: ...`). **Sessão expirada com cookies no perfil (quebra de 19–21/10/2026, 0 linha/turno):** o livro-razão dizia `sessão: logada` porque `_is_logged_in` só vê se o cookie de login EXISTE — o ML já não o aceitava e cobrava login/verificação de dispositivo em toda keyword. Conserto: relogar o perfil (`setup_local_profile.py --site mercadolivre`). **Login sem debug (10/11/2026):** o ML não conclui o login com o Chrome em `--remote-debugging-port` (preso em `/login/identification?challenge_id=...`) — o `setup_local_profile.py --site mercadolivre` agora fecha o Chrome de debug, abre o MESMO perfil sem a porta, espera o login e o fechamento da janela, reabre com a porta e confere abrindo a lista de Mais Vendidos (`--com-debug` volta ao antigo). O `session_grabber.py` não ajuda no modo Chrome local: a coleta lê o perfil, não `utils/sessions/`. Agora gate persistente com cookie de login vira `sessão: EXPIRADA (...)` no `detail` do heartbeat. **Relogin automático (Nov/2026, 3ª expiração em 2 semanas — 19–21/10, 25–27/10, 31/10–03/11, ML a 0–700 linhas/turno contra ~12 mil):** no 1º gate de login persistente do turno, o scraper reloga o perfil com `ML_EMAIL`/`ML_PASSWORD` do `.env` (fluxo compartilhado com o `--auto` em `utils/ml_login.py`) e refaz a SERP. **Uma tentativa por run, nunca na repescagem, só no Chrome local** (perfil persistente — o login vale para os turnos seguintes); 2FA/código por e-mail não é atravessado (desfecho vai ao `detail`: `sessão: RENOVADA no turno` ou `EXPIRADA (...; relogin automático: <motivo>)`). `RAC_ML_AUTO_RELOGIN=0` desliga. Sem as duas variáveis no `.env` do PC o comportamento é o antigo (relogar à mão). **Defesa extra (mesmo PR #408):** se o ML redesenhar a SERP, `_has_serp_cards` aceita a página por ≥ 6 links para produtos MLB distintos e `_select_items` cai num seletor **estrutural**; log `usando fallback 'estrutural (links de produto MLB)'` = hora de atualizar `_SELECTORS`. Teste manual do ML no PowerShell só exercita o perfil persistente com `$env:RAC_LOCAL_CHROME="1"`; sem ela o caminho alternativo (Playwright próprio, sessão capturada se houver) não reproduz o turno agendado e pode levar gate |
| Amazon | ✅ | `Qtd Sellers` de "X ofertas"; 1P vs 3P. **Buy box só existe no PDP** (a SERP não traz "Vendido por"). **Coletada no GitHub Actions** (Amazon-only, `collect_amazon_sellers.yml`, 3 turnos), NÃO no PC — dona da Amazon no `pipeline_registry` são os jobs `gh_amazon_*`. O job roda em modo **"observação do dia"** (`RAC_AMAZON_PDP_FRESH=1`): abre o PDP de **cada item, a cada run, SEM** o cache `data/amazon_sellers.json` (que congelaria o vendedor), nome canonizado — é o que dá buy box ao `seller_app`. Dois modos de resolução coexistem: `RAC_AMAZON_PDP_FRESH` (sem cache, lista inteira) e o antigo `RAC_AMAZON_PDP_BUYBOX=1` (com cache + teto de 40, para o painel interno). ⚠️ Não confundir com **Mais Vendidos** (`RAC_BESTSELLERS_AMAZON_PDP`) |
| Leroy Merlin | ✅ | Algolia API; 1P vs 3P marketplace. Seller 3P vem como **ObjectId opaco** — resolvido via PDP ("Vendido e entregue por") com cache persistente em `data/leroy_sellers.json` (1 PDP por seller novo, não por produto). **Buy box por produto (Set/2026):** a oferta 1P da Leroy NÃO aparece em `marketplaceSellers`, então 3P listado ≠ buy box 3P — o PDP de cada produto ambíguo é aberto a cada execução (~130/turno, sem cache persistente) e o vencedor do rótulo é gravado (`LEROY_BUYBOX_PDP=0` desliga; ver `docs/learnings/scraping-patterns.md`). **Preço do PDP (Out/2026):** sai do JSON-LD do PDP (`utils/leroy_price.py`), não de `averagePromotionalPrice` — **média** do índice que congelou o Split Vize Midea 12K a R$ 1.091,25 por meses (piso falso do Daily Price Vision). Indisponível ou sem leitura → linha SEM preço (`LEROY_PRECO_MEDIA_FALLBACK=1` volta à média; `LEROY_PRECO_PDP=0` desliga). Validar: `leroy_seller_probe.py --preco "URL"`. **PDP no Chrome local (29/10/2026):** com `RAC_LOCAL_CHROME=1` os PDPs (buy box, nome do seller, preço) abrem numa aba do Chrome real compartilhado — o Chrome próprio (perfil zerado) e o `requests` levam challenge (1,5 KB / HTTP 403). A passada de preço não espera o rótulo do seller (só o `ld+json`; `LEROY_PRECO_LD_TIMEOUT` em ms, padrão `4000`). Teste manual: `$env:RAC_LOCAL_CHROME="1"` + `python scripts/leroy_seller_probe.py --preco "URL" --browser`. Diagnóstico: `python scripts/leroy_seller_probe.py --scan "<keyword>"`. **Patrocinados (Nov/2026):** a Algolia só tem o orgânico, então a Leroy nunca entrava no 📣 Share of Voice. A mídia fica em duas prateleiras fora do grid — "Produtos patrocinados" na busca e outra no PDP — lidas no browser (Chrome local quando ligado) por `utils/leroy_ads.py` (âncora = texto do rótulo + id `_<dígitos>` do slug, nunca classe CSS). Busca: anúncio que também está no orgânico **marca a linha orgânica** (`Posição Patrocinada`, `Patrocinado? = Sim`) — uma 2ª linha do mesmo produto cairia na chave única `(keyword, produto)` do banco; o resto vira linha com `Posição Patrocinada = slot` e `Posição Geral = slot + orgânicos exibidos antes da prateleira` (`organic_before_shelf`; na busca real a prateleira vem DEPOIS dos 36 produtos, então os anúncios ficam em 37–46, fora do top-10). PDP: 1 linha por produto anunciado na keyword `PDP · <busca>`, categoria `Patrocinado PDP` (tipo `Anúncio em PDP` em `keyword_taxonomy`, fora do share de prateleira, do filtro de keyword e das métricas de busca do 📣 Share of Voice — aba própria 📌 Anúncios em PDP), frequência na `Tag Destaque` ("em N de M PDPs"). Custo: 1 página de busca + `LEROY_ADS_PDP_AMOSTRA` (padrão 2) PDPs com rolagem por keyword; os PDPs de buy box/preço são lidos de graça. Knobs: `LEROY_ADS_SERP=0`/`LEROY_ADS_PDP=0` desligam, `LEROY_ADS_TIMEOUT`/`LEROY_ADS_PDP_TIMEOUT` (ms). **Validado no PC coletor em 10/11/2026 (3º probe):** busca "ar condicionado" → 10 anúncios `retail media` lidos (Midea, LG, Philco, Elgin, Gallant, TCL), os 36 orgânicos (`data-gtm-partner-name="algolia"`) de fora, 1 anúncio também no orgânico. **PDP validado no mesmo dia (4º probe):** PDP 1572750548 (LG Dual Inverter 12K) → 10 anúncios `retail media` (LG, Philco, TCL, Elgin) lidos; as prateleiras de recomendação do PDP ("Produtos similares a…", "Produtos que você vai precisar", "Aproveite e leve junto" — `data-gtm-partner-name="OpenSearch"`) ficam de fora. **1º turno em produção (Fechamento 10/11/2026):** 201 linhas patrocinadas (183 de PDP em 23 keywords, 18 da busca em 7 de 38 keywords), mas o 📣 Share of Voice não mostrava a Leroy: o painel media só o top-10 da busca, e 17 dos 18 anúncios estão na Posição Geral 37+. A aba "Quem compra mídia" ganhou o quadro **share dos anúncios por plataforma em todas as posições** (`_sov_share_plataforma_marca`). Várias buscas gravaram só 1–2 anúncios (a prateleira cheia tem 10). **Suspeita, não confirmada:** leitura no meio da hidratação dos cards (ou pouca mídia naquela busca — ela gira). A leitura passou a levar a prateleira à tela e esperar a contagem de cards `retail media` estabilizar (`LEROY_ADS_CARDS_TIMEOUT`, ms, padrão 4000) — validar no turno seguinte comparando quantas buscas vêm com anúncio (7/38 no Fechamento de 10/11). O quadro por plataforma deduplica (`dedup_snapshot`) e não é desenhado com filtro de Marcas (o denominador precisa de todas). A mídia **gira a cada carregamento** (a mesma busca deu 10 anúncios variados às 17:21 e 3 só Midea às 17:28): uma leitura é amostra, por isso o PDP agrega "em N de M PDPs". Reconferir: `$env:RAC_LOCAL_CHROME="1"` + `python scripts/leroy_seller_probe.py --patrocinados "ar condicionado"` (grava `logs/leroy_ads_probe_busca.html`; com uma URL de PDP, `logs/leroy_ads_probe_pdp.html` — o dump antigo é apagado antes de cada execução, e PDP que redireciona é relatado como erro). **URL de busca quebrada (10/11/2026):** `/busca?term=<kw>` abre a página de erro ("não localizamos a página pesquisada") — a coleta orgânica não notou porque sai da Algolia, e o 1º probe voltou "sem anúncio". Agora a busca dos patrocinados detecta a página de erro (`is_not_found_page`), busca pelo **campo do próprio site** e aprende a URL que ele gerar (`serp_url_template`, log WARNING `URL de busca mudou: ...`); as keywords seguintes do run usam esse molde. **Formato novo (2º probe, 10/11/2026):** `/search?term=<kw>&searchTerm=<kw>&searchType=default` (copiado das sugestões do campo do site), já em `_build_url`. Só vale página com caminho `/search`/`/busca` e termo na query (`is_search_results_url`): a busca pelo campo foi parar na **home**, e a prateleira de patrocinados da home seria gravada como da keyword. O card do anúncio traz `data-gtm-item-list="Produtos Patrocinados"`/`data-gtm-partner-name="retail media"` (evidência) e `data-gtm-item-price` (preço praticado — o 1º `R$` do texto é o "de" riscado) |
| Google Shopping | ⚠️ | reCAPTCHA no browser próprio/headless. **Antídoto (Ago/2026):** `RAC_LOCAL_CHROME=1` conecta no Chrome real logado via CDP (mesmo caminho de ML/CB), com warm-up na home e resolução manual do reCAPTCHA na janela (`RAC_GOOGLE_MANUAL_CAPTCHA=0` desliga; `..._TIMEOUT` ajusta a tolerância). `Qtd Sellers` = nº de lojas comparando |
| Magalu | ✅ Python | `scrapers/magalu.py` — browser persistente (Akamai); seller 1P vs 3P. **Automatizado**. Extração em 3 parsers sobre o mesmo HTML: `__NEXT_DATA__` → RSC (`__next_f`, App Router) → cards do DOM. Muro de login (Ago/2026) é detectado e nomeado no log; antídoto: `python scripts/setup_local_profile.py --site magalu`. Diagnóstico pelo prefixo do dump em `logs/` (`login_`/`layout_`/`vazia_`) — ver `docs/cdp_magalu_collection.md` |
| Casas Bahia | ✅ | `scrapers/casas_bahia.py` — VTEX intelligent-search + **warm-up de cookies Akamai** (session curl_cffi persistente); `sellers[]` → buy box (`sellerDefault`) |
| Shopee | 🟡 Python | `scrapers/shopee.py` — API v4 + sessão capturada (curl_cffi). **Best-effort** sem proxy BR; flags Mall/Preferred+. No Chrome local a 2ª página vem do **clique em "próxima"**: `&page=1` na URL devolve a 1ª de novo (31/12/2026, `newest=0`). Página repetida é descartada e, após 3 buscas seguidas sem página nova, o run fica só na 1ª, a menos que a paginação já tenha funcionado nele (`_NEXT_PAGE_SELECTORS`). Node em `magalu_shopee/` fica como fallback |
| Fast Shop | ⏸️ | PerimeterX total block |
| Dealers | ✅ | De volta ao foco (Set/2026) — coletados **localmente** (IP residencial), `ACTIVE_PLATFORMS["dealers"]=True`. `DealerScraper` + `DEALER_CONFIGS` |

**Bloqueios Shopee/Casas Bahia:** causa raiz é o IP de datacenter (Oracle/GH
Actions marcado pelo Akamai/anti-bot antes do fingerprint). Maior ganho =
proxy residencial/móvel BR. Sem proxy: Casas Bahia destrava via warm-up; Shopee
fica instável (re-capturar sessão com `session_grabber.py --site shopee`).

### Common Issues & Solutions

| Issue | Solution |
|-------|----------|
| Playwright browsers not found | `python -m playwright install chromium` |
| Supabase upload ignored | Check `.env` has `SUPABASE_KEY` (service_role) |
| Dealer returns 0 products | Check `logs/dealer_debug_<name>_p1.html` |
| Wrong turno (Abertura/Fechamento) | Run `python scripts/fix_turno.py --confirm` |
| VM Oracle OOM | Verify swap: `free -h`, `sudo swapon --show` |
| Log diz `[Histórico] … → local:C:\...` | `.env` daquele host sem `GDRIVE_*` — `python scripts/gdrive_setup.py --client-secrets CAMINHO.json` (caminho real do JSON do OAuth) |
| Notebook sem lib nova do `requirements.txt` | `scripts\ensure_deps.bat --force` (a coleta agendada já roda isso a cada run) |
| Telegram notification fails | Test token: `curl https://api.telegram.org/bot<TOKEN>/getMe` |
| `Sync API inside the asyncio loop` | Alguém abriu um 2º `sync_playwright()` na thread. Use `scrapers/playwright_runtime.acquire()/release()` — nunca `sync_playwright().start()` direto (ver COMMON_MISTAKES #21) |
| `Target page, context or browser has been closed` em série | A janela do Chrome do `RAC_LOCAL_CHROME` foi fechada. LocalBrowser reconecta sozinha (Ago/2026). Se persiste: reabra o perfil: `python scripts/setup_local_profile.py --site magalu` |
| Chrome CDP morto / reconexão infinita | LocalBrowser detecta e aborta (Ago/2026); fallback automático para curl_cffi. Se curl_cffi também bloqueado, retorna 0 produtos (circuit breaker após 5 keywords bloqueadas) |
| `pricetrack_api_import.py` preso em "limite de exports concorrentes (429) — aguardando slot" | Exports órfãos de execuções interrompidas seguram os 3 slots da organização (a API não cancela export). Desde Set/2026 o import **adota** o export da execução anterior em vez de duplicá-lo (diário em `imports/pricetrack/api/exports_state.json`) e, depois de 2 min preso, lista quem segura cada slot. Para ver à mão: `python -m pricetrack_api exports` |
| Shopee 403 em todas as keywords | Sessão vencida (>24h, agora avisada como WARNING no log): `python utils/session_grabber.py --site shopee` — ou rode com `RAC_LOCAL_CHROME=1` |

### CSV Output Columns

> **Foco (Mai/2026):** buy box, sellers e insights. Preço agora é **secundário**.
> Colunas novas: `Patrocinado?`, `Buy Box Seller`, `Qtd Sellers`, `Tipo Seller`,
> `Reputação Seller`. DB: `docs/migrations/003_add_buybox_seller_columns.sql`.
>
> **Identidade da oferta (Ago/2026):** `ID Produto Marketplace`,
> `ID Oferta Marketplace`, `ID Seller`, `URL Canônica`, `Offer Key` — anexadas
> no FIM do CSV. DB: `docs/migrations/014_offer_identity.sql`.

```
Data; Turno; Horário; Analista; Plataforma; Tipo Plataforma;
Keyword Buscada; Categoria Keyword; Marca Monitorada; Produto / SKU;
Posição Orgânica; Posição Patrocinada; Posição Geral; Patrocinado?;
Buy Box Seller; Qtd Sellers; Tipo Seller; Reputação Seller;
Seller / Vendedor; Fulfillment?; Avaliação; Qtd Avaliações; Tag Destaque;
Preço (R$); URL Produto; Screenshot Busca; Screenshot Produto;
ID Produto Marketplace; ID Oferta Marketplace; ID Seller; URL Canônica; Offer Key
```

### Coletas Python como auditoria do PriceTrack (Out/2026) 🆕

**O que aconteceu (16/10/2026):** conferindo o PriceTrack contra as nossas
coletas: degrau de volume em 02/10 (1,49 mi → 548 mil ofertas/dia, com a nossa
coleta estável ±6%), zero oferta indisponível em 14 dias (sinal de último preço
repetido), Shopee fora, e o menor preço por SKU divergindo >15% em ~30% dos
pares. No MESMO vendedor o preço bate (64–87% dentro de 5%); a divergência vem
do conjunto de vendedores — o nosso mais barato estava no PriceTrack em só
17–35% dos SKUs.

**Bug nosso corrigido:** `normalize_product_name` reescrevia kit de instalação,
peça, meia unidade e "kit 2" para o nome canônico do modelo, e o gatilho
`trg_resolve_familia_coletas` casava com o SKU (`MAPEADO`) — R$ 255 de kit na
série do TCL 9.000. Agora `utils/offer_kind.py` classifica o anúncio
(UNIDADE / ACESSORIO / PARCIAL / MULTIPLO / COM_INSTALACAO) e só UNIDADE ganha
nome canônico; o resto mantém o título cru e fica sem SKU (continua na coleta:
share, posição, buy box). Linhas antigas já gravadas com nome canônico não
mudam — a auditoria as reclassifica pelo slug da URL.

```bash
python scripts/pricetrack_audit.py                  # ontem: logs/pricetrack_audit_<data>.md/.json
python scripts/pricetrack_audit.py --data 2026-10-15 --strict
```

**Regras duras:**
1. Série de preço por SKU e comparação com o PriceTrack só com anúncio de
   UNIDADE. Na dúvida o classificador diz UNIDADE (só exclui com evidência).
2. Ao mexer nas regras de `offer_kind`, valide contra URLs REAIS de `coletas`
   — "com controle remoto" (atributo), o slug da Amazon sem "ar" e o
   `kit9426` (código de produto da Frigelar) já enganaram a primeira versão.
3. A auditoria aponta divergência, não decide quem está certo: cada caso vai
   com a URL para conferência na tela. Degrau do PriceTrack só conta se a
   nossa coleta não caiu junto.
4. Comparação por vendedor ignora `seller` placeholder (Amazon/Casas Bahia sem
   `buy_box_seller`), como no Cockpit.

### Preço do PriceTrack — base explícita (`price_basis`, Set/2026) 🆕

O importador da API colapsava os quatro preços de cada oferta (`spotPrice`,
`pixPrice`, `forwardPrice`, `priceFrom`) no **primeiro não-nulo**: gravava o
`spot` quando o painel mostra o **PIX** (~10% a mais em toda a Magazine Luiza),
caía no preço **a prazo** quando faltava à vista e **nunca filtrava `status`**.
36 dias / 1.004.567 linhas saíram assim, e o número parecia plausível — só não
fechava com o painel.

Agora o preço é **`best_cash` = menor entre spot e PIX, só ofertas
`AVAILABLE`** (o mesmo contrato de `pricetrack_api.normalize.effective_price`),
e cada linha carimba `price_basis`. Migração
`migrations/006_pricetrack_price_basis.sql` (aplicada 02/09/2026) — colunas
`price_basis`, `last_price`, `last_hour`, `spot_min_price`, `pix_min_price`,
`obs_count`, `unavailable_count`.

```bash
python scripts/pricetrack_price_audit.py --data 2026-09-01   # o que a API entrega, cru
python scripts/pricetrack_price_audit.py --status-backfill   # quanto ainda está errado
python scripts/pricetrack_api_import.py --force --start 2026-07-28 --end 2026-09-01
python -m pricetrack_api exports                             # quem segura os 3 slots (429)
```

> **O reimport pode ser interrompido e retomado (Set/2026).** A API do PriceTrack
> permite 3 exports concorrentes por organização e **não tem cancelamento**: até
> Set/2026, cada Ctrl+C largava um export órfão segurando um slot, e a execução
> seguinte criava outro para a mesma data e tomava 429 — o loop "aguardando
> slot" que travou o backfill dos 36 dias. Agora o id do export é gravado em
> `imports/pricetrack/api/exports_state.json` assim que o POST volta e a próxima
> execução **adota** o export em vez de duplicá-lo (`pricetrack_api/journal.py`).
> O console também deixou de parecer travado: heartbeat em INFO de cada export em
> voo e, depois de 2 min preso em 429, o censo que nomeia o dono de cada slot.

**Regras duras:**
1. Base de preço nunca é implícita — **ausência de `price_basis` se lê como
   base antiga** (`spot_legacy`), nunca como "provavelmente está certo".
2. **Preço a prazo não preenche buraco de preço à vista.** Sem à vista, a linha
   é rejeitada com motivo (`FORWARD_PRICE_ONLY`), não convertida.
3. **Indisponível não compete** no piso — mas a linha sobrevive com preço
   `NULL` e `unavailable_count > 0` (apagar perderia o share of shelf).
   `status` é comparado **estritamente** contra `AVAILABLE`: valor inesperado
   conta como indisponível (com WARNING nomeando a grafia). Única exceção,
   deliberada: export **sem a coluna** `status` — aí não há o que filtrar e
   tudo entra, com WARNING.
4. **Uma linha de `pricetrack_daily` não é uma oferta**: é N coletas do dia
   colapsadas (`obs_count`). O painel mostra a **última coleta**
   (`last_price`); `min_price` é o piso da janela — outra pergunta.

⏳ **Pendente:** reimport dos 36 dias (roda no PC coletor — o PIX não existe na
tabela, só no NDJSON bruto). Enquanto não roda, todo preço derivado do
PriceTrack está ~10% alto onde há PIX, inclusive Buy Box/moda/mediana e a
análise de MAP em `app.py`. Diagnóstico: `docs/PRICETRACK_FIDELIDADE.md`.

### Identidade da oferta — `utils/offer_identity.py` (Ago/2026) 🆕

Antes da Fase 1 da auditoria, ASIN, MLB, `itemid` da Shopee, `productId` do
Magalu e `idLojista` da Casas Bahia eram extraídos, usados para montar a URL e
**descartados** — sem id de oferta não existe série histórica.

**Três conceitos, deliberadamente separados:**
- `marketplace_product_id` — id de PRODUTO (um produto tem N ofertas);
- `marketplace_offer_id` — id da OFERTA, **só quando o marketplace expõe um**
  (ML e Shopee). **Nunca sintetizado** — id inventado parece autoridade que o
  dado não tem;
- `offer_key` — chave DERIVADA e VERSIONADA (`v1|`), sempre preenchida. Escada
  de precedência: offer id → product+seller → product → hash da URL canônica →
  hash do título. O seller é anexado também aos degraus derivados, senão dois
  lojistas na mesma página colapsam numa série só.

**Regra dura:** ids passados pelo coletor têm precedência sobre os derivados da
URL — quem leu `data-asin` tem dado de primeira mão. Ao mexer nos regex de
identidade, valide contra URLs REAIS da base (`tests/test_offer_identity.py`
usa amostra de produção); regex escrito contra formato imaginado quebra na
primeira coleta.

### Nome canônico de seller — `utils/seller_names.py` (Ago/2026) 🆕

Cada marketplace impõe um formato de apelido ao **mesmo** lojista: o ML usa
nickname colado e minúsculo, com sufixo numérico quando o nome já existe
(`friopecas`, `frigelar2`, `leveros3`); a Amazon usa a razão comercial
acentuada (`Friopeças`, `Belmicro Oficial`); a Magalu grava o slug da loja
(`lojawebcontinentalmarketplace`). Sem colapsar isso o share de buy box
**fatia um dealer em várias linhas e o ranking mente sobre quem lidera** —
Web Continental aparecia como 5 sellers (12,3% no total) com o maior pedaço
marcando 7,1%, atrás de dois concorrentes que na verdade estavam abaixo dele.

`SELLER_GROUPS` é `{nome canônico: [grafias observadas]}`. A chave de
comparação ignora caixa, acento, pontuação e `®`, então basta **uma grafia por
stem diferente** — "Ar Certo"/"ar-certo"/"ARCERTO" colapsam sozinhos.

**Duas regras duras:**
1. O nome canônico é sempre uma grafia **observada** na coleta ou o `nome` já
   padronizado em `bestsellers/config.py`. Canônico inventado parece autoridade
   que o dado não tem e some do de-para na 1ª conferência contra a tela.
2. Variante só entra com **identidade confirmada**. Apelido opaco (`mgshopgra`)
   passa inalterado — agrupar por semelhança de string transfere buy box de um
   seller para outro, pior que a fragmentação que isto resolve. Por isso
   `CLIMAMIX` ≠ Clima Rio e `Bela Magazine` ≠ Magazine Luiza. `GoCompras` era
   o exemplo canônico disso até 05/09/2026, quando o mantenedor confirmou a
   identidade (grupo "Denteck"); `Comprebel` também deixou de ser canônico
   próprio e virou variante de "Bel Micro" na mesma confirmação.

Aplicado em 4 pontos, todos pelo mesmo módulo:

| Ponto | Onde | Efeito |
|-------|------|--------|
| Escrita (coleta) | `scrapers/base.py::_build_record` | linha nova já nasce canônica |
| Escrita (ranking) | `bestsellers/models.py::__post_init__` | seller do PDP idem |
| Backfill | `utils/supabase_maintenance.py::normalize_platforms_sellers_in_supabase` | reescreve `seller`/`buy_box_seller` do histórico (etapa 6 da automação ADMIN) |
| Leitura | `app.py::_apply_seller_canonical` | rede de segurança p/ o histórico frio (Parquet), que é imutável |

⚠️ **`plataforma` e `seller` são namespaces DIFERENTES.** A plataforma
canônica é `WebContinental` (chave de `config.PLATFORM_TYPE`); o seller
canônico é `Web Continental` (nome de lojista). Unificar os dois quebra o
filtro de plataforma do dashboard.

⚠️ **O filtro do dashboard re-expande.** O dropdown oferece só o canônico, mas
`_expand_sellers` devolve as grafias **brutas** ao PostgREST — sem isso
filtrar por "Web Continental" não casa com as linhas gravadas como
`continentalcenter` e o recorte volta vazio.

### Token Cost Estimates (for AI assistants)

| Document | Tokens | Auto-loaded? |
|----------|--------|-------------|
| CLAUDE.md | ~25,000 | Yes |
| .claude/COMMON_MISTAKES.md | ~8,000 | Yes |
| .claude/QUICK_START.md | ~1,100 | Yes |
| .claude/ARCHITECTURE_MAP.md | ~2,200 | Yes |
| **Session start total** | **~35,000** | |
| docs/learnings/*.md | ~1,000-3,000 each | No (task-specific) |

*(Estimativa por tamanho em bytes / 4, medida em 24/10/2026.)*

---

## Appendix: Do's and Don'ts

### Do's ✅

- Use type hints on all function signatures
- Log with appropriate levels (debug/info/warning/error/success)
- Handle edge cases explicitly (None, empty strings, missing elements)
- Test scraper changes with `--no-headless` before deploying
- Update documentation when adding/changing features
- Use the retry decorator (`@retry`) on network operations
- Rotate browser proactively for Radware-protected sites
- Use UTF-8 BOM for CSV output (Excel PT-BR compatibility)

### Don'ts ❌

- Never use bare `except:` clauses
- Never skip error handling for network requests
- Never assume CSS selectors are stable across deployments
- Never hardcode credentials or API keys
- Never commit `.env` files or debug HTML dumps
- Never ignore CAPTCHA/blocking detection
- Never use print() instead of logger
- Never assume timezone is BRT — always use `now_brt()`

---

*Last updated: October 29, 2026 (v5.7)*  
*Latest changes (29/10/2026): preço da Leroy lido no JSON-LD do PDP (`utils/leroy_price.py`) no lugar da média `averagePromotionalPrice`; alarme fonte a fonte dos Mais Vendidos (`bestsellers/cobertura.py`, Leroy parada desde 07/10); 📡 radar de marcas em ascensão (`bestsellers/radar.py`); radar meteorológico clima × venda (`utils/clima.py`, `clima_daily.yml`, migração 021, página 🌡️ Clima × Vendas).*  
*Anterior (24/10/2026): revisão das instruções contra o código. `README.md` reescrito como retrato do estado atual (o antigo, com o histórico de validações, foi para `docs/archive/README_HISTORICO_ATE_SET2026.md`); corrigidos aqui: Mais Vendidos segue coletado e `local_bestsellers` já está no registro (falta só a tarefa no agendador); estágios C/D do turno; briefing lê o Supabase (Session Pooler), não a Aiven; VM Oracle marcada como standby; workflows e módulos novos na árvore; contagem de testes (2.505 + 62 pulados, CI inclui `pricetrack_dashboard/tests`). `.claude/QUICK_START.md`, `.claude/ARCHITECTURE_MAP.md`, `docs/QUICK_REFERENCE.md` e `docs/INDEX.md` atualizados; textos do job `local_tier_migration` deixaram de falar em janela de 15 dias.*  
*Anterior (30/09/2026): validação do dashboard contra o banco — o Overview virou **🏠 Cockpit do Trade** (share de prateleira da Midea Carrier nas buscas genéricas, batalha por keyword, defesa/conquista de marca, buy box das ofertas Midea, preço de vitrine por BTU, alertas e cobertura; `docs/COCKPIT_TRADE.md`), filtros globais passaram a valer para todas as páginas (Período único + Canal novo + herança de Plataformas/Marcas), keywords agrupadas por tipo de busca sem as vitrines de dealer, filtro de seller pelo seller efetivo (buy box), limpeza do sufixo "e mais" do Google Shopping e do byline de marca da Amazon, e fim da gravação dupla de cada turno do PC coletor (`utils/run_sidecar.py`). Ver a seção "Cockpit do Trade + filtros globais únicos".*  
*Anterior (23/09/2026): correção pós-incidente — a janela quente voltou do Aiven para o **Supabase** em 22/09/2026 (`docs/RETORNO_SUPABASE.md`, `RAC_HOT_WINDOW_DAYS=2`), mas `docs/briefing_diario_prompt.md` e `docs/BRIEFING_LOCAL_SETUP.md` continuaram exigindo/documentando um conector Postgres apontado pra **Aiven** — o PASSO 0 chegava a proibir explicitamente o Supabase. Efeito: o conector local, se apontado (por essas instruções) pra Aiven, lê um banco congelado desde a virada (sem coleta nova) e reproduz o mesmo padrão de falso "outage" do incidente de 12–17/09. Corrigido: todos os pontos de `briefing_diario_prompt.md` que citavam "Aiven" como origem de dado (PASSO 0, 3, 5, 6, 7.3) agora dizem Supabase; `BRIEFING_LOCAL_SETUP.md` §1 reescrita para apontar o conector `postgres` pro **Session Pooler do Supabase** (conexão direta, sobrevive a uma restrição de cota na API REST — `docs/RETORNO_SUPABASE.md` §5.1) em vez da Aiven; comentários de `scripts/run_briefing_diario.bat` e `scripts/setup_briefing_scheduler.ps1` idem. Nova seção "Banco intercambiável" acima recebeu um aviso de reversão no topo, para não ser lida como estado atual. Também confirmado nesta sessão: o projeto Supabase (`ailbsczkrympslpjwwko`) segue com `status=ACTIVE_HEALTHY` e a conexão Postgres direta respondendo normalmente (banco em 125 MB, bem abaixo dos 500 MB) mesmo com o painel mostrando PostgREST/Auth "Unhealthy" e o banner "Services restricted" — condizente com a nota de `RETORNO_SUPABASE.md` §5.1 de que a reavaliação da cota pela plataforma leva minutos a algumas horas após o banco encolher, e não há ação de API/dashboard disponível para acelerá-la; se persistir muitas horas com o banco pequeno, checar Organization Settings → Billing para uma restrição distinta (billing), não de tamanho.*
*Anterior (18/09/2026, 2): o briefing diário v2 completo foi movido para rodar **localmente** (Claude Code CLI headless no PC coletor) porque o Cowork/claude.ai não tem conector MCP Postgres genérico para o Aiven (só serviços com OAuth publicado no diretório, tipo Supabase/Neon). Novo `docs/briefing_diario_prompt.md` (prompt versionado, com as correções de schema já aplicadas), `scripts/run_briefing_diario.bat` + `scripts/setup_briefing_scheduler.ps1` (tarefa `RAC_Briefing_0700`, 07:00 BRT), `docs/BRIEFING_LOCAL_SETUP.md` (setup único: conector Postgres/Aiven read-only, conector Notion via OAuth, GitHub Pages). O painel deixou de ser Artifact da claude.ai (ferramenta ausente no Claude Code CLI) e virou página estática em `docs/painel/index.html`, publicada via GitHub Pages a cada push do próprio briefing.*
*Anterior (18/09/2026): nova seção "Briefing/resumo diário — nunca consultar o banco de memória" — documenta o incidente de 12–17/09/2026 (tarefa agendada `painel-trade-rac-7h` publicou "outage total" no Notion 3 dias seguidos porque consultava um schema de `pricetrack_daily` inventado contra o projeto Supabase antigo, já descontinuado pela migração Aiven) e fixa a regra dura: nunca escrever SQL de schema de memória, sempre passar por `utils/db.py`/`briefing_gate.py`/`pricetrack_capacity_audit.py`, `pipeline_heartbeat` usa `job_id` (não `job_name`), e sem conector Postgres/Aiven configurado o resultado é reportar o bloqueio, nunca fabricar diagnóstico.*
*Anterior (06/09/2026): documentado o **Track Position Seller** (`seller_app/`) — app novo, separado do dashboard interno, publicado em Fase 1 do spin-off (`docs/TRACK_POSITION_SELLER.md`). Fato com sujeito seller em `seller_offer_daily` (migrações 016/017), 5 abas de insight, chave `anon` só-leitura + RLS. Nova seção "Track Position Seller — painel do lojista" abaixo.*
*Anterior (06/09/2026): Amazon migrada para um coletor **Amazon-only no GitHub Actions** (`collect_amazon_sellers.yml`, 3 turnos 8h/14h/20h) que abre o PDP de cada item para ler a buy box (modo `RAC_AMAZON_PDP_FRESH=1`, sem cache, alimenta o `seller_app`). Saiu da varredura do PC; posse migrou para `gh_amazon_*` no `pipeline_registry`. Novo override `RAC_TURNO` crava o turno de um run agendado (get_turno), imune ao atraso do cron do Actions.*
*Anterior (04/09/2026): correção factual — Mais Vendidos NÃO foi descontinuado, coleta e grava todo dia (conferido no Supabase); o que falta é o job no `pipeline_registry.py`, e por isso 7 das 20 fontes estão mudas sem ninguém cobrar — a única que importa é `casasbahia` (marketplace), as outras 6 são site próprio e não são prioridade*
*Anterior: PC coletor como dono ÚNICO de oferta/posição em 3 turnos (08:00 Abertura / 14:00 Tarde / 20:00 Fechamento) coletando TODAS as plataformas + dealers; `get_turno()` passou a 3 turnos; Mais Vendidos descontinuado da coleta agendada; cron do `collect.yml` e VM Oracle desligados como coletores; `pipeline_registry.py` reescrito para o coletor único*  
*Anterior: Confiabilidade da pipeline — livro-razão de execução (`pipeline_heartbeat`), supervisor `pipeline_watch.py`, portão do briefing `briefing_gate.py`, contenção `pipeline_heal.py` e o mapa `docs/MAPA_COLETAS.md`; a ausência de execução virou evento*  
*Maintained by: RAC Position Tracker Team*
