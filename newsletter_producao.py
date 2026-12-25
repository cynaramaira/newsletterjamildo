import os
import json
import re
import smtplib
import urllib.parse
from datetime import datetime, timezone, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import gspread
import requests
from bs4 import BeautifulSoup
from google.analytics.data_v1beta import BetaAnalyticsDataClient
from google.analytics.data_v1beta.types import (
    DateRange,
    Dimension,
    Metric,
    OrderBy,
    RunReportRequest,
)

# 1. Configurações de ambiente e credenciais
conteudo_credenciais = os.getenv("GA4_CREDENTIALS_JSON")
if conteudo_credenciais:
    with open("credenciais.json", "w", encoding="utf-8") as f:
        f.write(conteudo_credenciais.strip())

os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = "credenciais.json"
GA4_PROPERTY_ID = os.getenv("GA4_PROPERTY_ID", "443865423")

BREVO_SMTP_LOGIN = os.getenv("BREVO_SMTP_LOGIN", "")
BREVO_SMTP_KEY = os.getenv("BREVO_SMTP_KEY", "")
EMAIL_REMETENTE = os.getenv("EMAIL_REMETENTE", "contato@jamildo.com")

HEADERS_REQUISICAO = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

DIAS_SEMANA = {
    0: "segunda-feira",
    1: "terça-feira",
    2: "quarta-feira",
    3: "quinta-feira",
    4: "sexta-feira",
    5: "sábado",
    6: "domingo",
}


def aplicar_utm(url):
    """Adiciona os parâmetros de rastreamento para alimentar o GA4 e o News Consumer Insights."""
    separador = "&" if "?" in url else "?"
    return f"{url}{separador}utm_source=newsletter&utm_medium=email&utm_campaign=giro_jamildo"


def gerar_link_descadastro(email_leitor):
    """Gera link mailto: pré-preenchido com o e-mail do leitor para solicitar cancelamento."""
    assunto = urllib.parse.quote("Cancelar inscrição na newsletter Jamildo.com")
    corpo = urllib.parse.quote(
        f"Olá, equipe do Jamildo.com.\n\n"
        f"Solicito o cancelamento da inscrição da newsletter para o e-mail: {email_leitor}\n"
    )
    return f"mailto:jamildo.com@gmail.com?subject={assunto}&body={corpo}"


def obter_titulo_newsletter():
    """Gera o assunto dinâmico com dia da semana e data no horário de Brasília."""
    fuso_brasilia = timezone(timedelta(hours=-3))
    agora = datetime.now(fuso_brasilia)
    nome_dia = DIAS_SEMANA[agora.weekday()]
    data_formatada = agora.strftime("%d/%m")
    return f"Giro Jamildo: Destaques desta {nome_dia} ({data_formatada})"


def nome_arquivo_override_hoje():
    """Retorna o nome do arquivo temporário de hoje no formato edicao-DD-MM.json."""
    fuso_brasilia = timezone(timedelta(hours=-3))
    data_str = datetime.now(fuso_brasilia).strftime("%d-%m")
    return f"edicao-{data_str}.json"


def ler_override_do_dia():
    """Procura o arquivo temporário edicao-DD-MM.json na raiz do repositório."""
    nome_arquivo = nome_arquivo_override_hoje()
    if os.path.exists(nome_arquivo):
        try:
            with open(nome_arquivo, "r", encoding="utf-8") as f:
                print(f"Arquivo temporário encontrado: {nome_arquivo}")
                return json.load(f)
        except Exception as e:
            print(f"Erro ao ler {nome_arquivo}: {e}. Seguindo fluxo padrão.")
    return None


def converter_markdown_para_html(texto_md):
    """Converte Markdown simples (#, ##, **, *, [link](url)) para HTML estilizado no padrão Jamildo.com."""
    blocos = []
    linhas = texto_md.strip().splitlines()
    for linha in linhas:
        l = linha.strip()
        if not l:
            continue
        l = re.sub(
            r'\[([^\]]+)\]\((https?://[^\)]+)\)',
            r'<a href="\2" target="_blank" style="color: #024796; font-weight: bold; text-decoration: underline;">\1</a>',
            l
        )
        l = re.sub(r'\*\*([^\*]+)\*\*', r'<strong>\1</strong>', l)
        l = re.sub(r'\*([^\*]+)\*', r'<em>\1</em>', l)
        if l.startswith("## "):
            blocos.append(f'<h3 style="margin: 18px 0 8px 0; font-size: 17px; color: #024796;">{l[3:]}</h3>')
        elif l.startswith("# "):
            blocos.append(f'<h2 style="margin: 0 0 12px 0; font-size: 21px; color: #024796; line-height: 1.3;">{l[2:]}</h2>')
        elif l.startswith("- ") or l.startswith("* "):
            blocos.append(f'<p style="margin: 0 0 8px 14px; font-size: 15px; line-height: 1.6; color: #333333;">• {l[2:]}</p>')
        else:
            blocos.append(f'<p style="margin: 0 0 14px 0; font-size: 15px; line-height: 1.6; color: #333333;">{l}</p>')
    return "\n".join(blocos)


def carregar_inscritos_google_sheets(nome_planilha="Inscritos Newsletter Jamildo"):
    """
    Lê e consolida os e-mails da Página1 (Reader Revenue - Col A)
    e da aba do Forms (Respostas ao formulário 2 - Col B).
    Mantém privacidade total: nenhum endereço é impresso nos logs.
    """
    try:
        gc = gspread.service_account(filename="credenciais.json")
        arquivo = gc.open(nome_planilha)

        # 1. Base principal do Reader Revenue (Coluna A)
        aba_rrm = arquivo.worksheet("Página1")
        valores_rrm = aba_rrm.col_values(1)
        emails_rrm = valores_rrm[1:] if len(valores_rrm) > 1 else []

        # 2. Base do formulário das redes sociais (Coluna B)
        emails_forms = []
        try:
            aba_forms = arquivo.worksheet("Respostas ao formulário 2")
            valores_forms = aba_forms.col_values(2)  # Coluna B: Endereço de e-mail
            emails_forms = valores_forms[1:] if len(valores_forms) > 1 else []
        except Exception:
            pass

        # Consolida listas, valida formato básico e remove duplicatas
        todos_emails = emails_rrm + emails_forms
        inscritos = [e.strip() for e in todos_emails if "@" in e and "." in e]
        inscritos_unicos = list(dict.fromkeys(inscritos))

        print(f"Base de leitores carregada: {len(inscritos_unicos)} inscrito(s) ativo(s).")
        return inscritos_unicos
    except Exception as e:
        print(f"Erro ao ler inscritos no Google Sheets: {e}")
        return [EMAIL_REMETENTE]


def extrair_metadados_materia(url, limite_dias=0):
    """
    Acessa a matéria e verifica se foi publicada estritamente no prazo permitido.
    limite_dias=0 exige publicação na data exata de hoje.
    """
    registro = {
        "url": url,
        "titulo": "",
        "linha_fina": "",
        "imagem": "",
        "data": None,
        "valida": False
    }

    try:
        resp = requests.get(url, headers=HEADERS_REQUISICAO, timeout=12)
        if resp.status_code != 200:
            return registro

        sopa = BeautifulSoup(resp.text, "html.parser")

        # 1. Título
        tag_og_title = sopa.find("meta", property="og:title")
        if tag_og_title and tag_og_title.get("content"):
            titulo_bruto = tag_og_title["content"]
        else:
            tag_h1 = sopa.find("h1")
            titulo_bruto = tag_h1.text.strip() if tag_h1 else ""

        titulo_limpo = (
            titulo_bruto.replace("Jamildo · ", "")
            .replace(" - Jamildo", "")
            .replace(" | Jamildo.com", "")
            .strip()
        )

        if not titulo_limpo or len(titulo_limpo) < 15:
            return registro
        if titulo_limpo.lower().startswith("busca:") or "pesquisa" in titulo_limpo.lower():
            return registro

        registro["titulo"] = titulo_limpo

        # 2. Data de publicação (Trava estrita: apenas hoje por padrão)
        tag_data = (
            sopa.find("meta", property="article:published_time")
            or sopa.find("meta", attrs={"name": "pubdate"})
            or sopa.find("meta", property="og:published_time")
        )

        fuso_brasilia = timezone(timedelta(hours=-3))
        hoje = datetime.now(fuso_brasilia).date()

        if tag_data and tag_data.get("content"):
            texto_data = tag_data["content"][:10]
            try:
                data_materia = datetime.strptime(texto_data, "%Y-%m-%d").date()
                registro["data"] = data_materia
                diferenca = (hoje - data_materia).days
                if diferenca > limite_dias:
                    return registro
            except Exception:
                pass

        # 3. Linha fina
        tag_og_desc = sopa.find("meta", property="og:description") or sopa.find("meta", attrs={"name": "description"})
        if tag_og_desc and tag_og_desc.get("content") and not tag_og_desc["content"].startswith("Listagem de"):
            registro["linha_fina"] = tag_og_desc["content"].strip()
        else:
            seletor_sub = sopa.select_one(".col-content p.lead, .subtitulo, .linha-fina")
            if seletor_sub:
                registro["linha_fina"] = seletor_sub.text.strip()

        # 4. Imagem
        tag_og_img = sopa.find("meta", property="og:image")
        if tag_og_img and tag_og_img.get("content"):
            registro["imagem"] = tag_og_img["content"].strip()
        else:
            seletor_img = sopa.select_one(".col-content img, article img")
            if seletor_img and seletor_img.get("src"):
                registro["imagem"] = seletor_img["src"].strip()

        if registro["imagem"] and not registro["imagem"].startswith("http"):
            registro["imagem"] = f"https://jamildo.com{registro['imagem']}"

        registro["valida"] = True

    except Exception as erro:
        print(f"Erro ao processar {url}: {erro}")

    return registro


def obter_ultimas_noticias_portal():
    """Busca as notícias recém-publicadas diretamente na capa e no canal de últimas."""
    urls = []
    fontes = [
        "https://jamildo.com/canal/ultimas-noticias",
        "https://jamildo.com/"
    ]

    for fonte in fontes:
        try:
            resp = requests.get(fonte, headers=HEADERS_REQUISICAO, timeout=12)
            if resp.status_code == 200:
                sopa = BeautifulSoup(resp.text, "html.parser")
                for link in sopa.find_all("a", href=True):
                    href = link["href"].strip()
                    if href.endswith(".html") and not any(p in href for p in ["/canal/", "/categoria/", "/tags/", "/tag/"]):
                        url_comp = href if href.startswith("http") else f"https://jamildo.com{href}"
                        if url_comp not in urls:
                            urls.append(url_comp)
        except Exception as e:
            print(f"Erro ao ler {fonte}: {e}")

    return urls


def consultar_mais_lidas_ga4():
    """Consulta os acessos de hoje no GA4."""
    try:
        cliente = BetaAnalyticsDataClient()
        solicitacao = RunReportRequest(
            property=f"properties/{GA4_PROPERTY_ID}",
            dimensions=[Dimension(name="pagePath")],
            metrics=[Metric(name="screenPageViews")],
            date_ranges=[DateRange(start_date="today", end_date="today")],
            order_bys=[OrderBy(metric=OrderBy.MetricOrderBy(metric_name="screenPageViews"), desc=True)],
            limit=50,
        )
        resposta = cliente.run_report(solicitacao)
    except Exception as e:
        print(f"Aviso no GA4: {e}. Passando para o feed do portal.")
        return []

    candidatas = []
    bloqueios = ["/busca", "/search", "/tags/", "/tag/", "/categoria/", "/canal/", "gsc.tab", "?q="]

    for linha in resposta.rows:
        caminho = linha.dimension_values[0].value.strip()
        caminho_base = caminho.split("?")[0].split("#")[0].rstrip("/")

        if len(caminho_base) <= 3 or any(b in caminho.lower() for b in bloqueios):
            continue

        caminho_limpo = caminho_base.replace("/amp/", "/")
        url = f"https://jamildo.com{caminho_limpo}"
        if url not in candidatas:
            candidatas.append(url)

    return candidatas


def construir_html_texto_livre(texto_md, faixa_email="Giro Diário · Mensagem Especial", titulo="", link=""):
    """Monta uma newsletter composta apenas por texto em Markdown nas cores do Jamildo.com."""
    conteudo_html = converter_markdown_para_html(texto_md)
    bloco_titulo = (
        f'<h2 style="margin: 0 0 16px 0; font-size: 20px; color: #024796; '
        f'border-bottom: 2px solid #f83d03; padding-bottom: 8px;">{titulo}</h2>'
        if titulo else ""
    )
    botao_html = ""
    if link:
        botao_html = f"""
        <div style="text-align: center; margin-top: 20px;">
            <a href="{link}" target="_blank" style="display: inline-block; background-color: #f83d03; color: #ffffff; padding: 11px 22px; border-radius: 4px; text-decoration: none; font-weight: bold; font-size: 14px;">
                Acessar agora &rarr;
            </a>
        </div>
        """

    return f"""<!DOCTYPE html>
<html lang="pt-br">
<head><meta charset="utf-8"></head>
<body style="margin: 0; padding: 25px 0; background-color: #f0f2f5; font-family: Arial, Helvetica, sans-serif;">
    <table align="center" border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; background-color: #ffffff; border-radius: 8px; overflow: hidden; border: 1px solid #e0e0e0;">
        <tr>
            <td align="center" style="background-color: #024796; padding: 22px;">
                <img src="https://jamildo.com/media/uploads/brancologojamildo_6xe6mA0.png" alt="Jamildo.com" width="180" style="display: block; max-width: 180px;">
            </td>
        </tr>
        <tr>
            <td style="background-color: #f83d03; padding: 6px 20px; text-align: center; color: #ffffff; font-size: 12px; font-weight: bold; letter-spacing: 0.5px;">
                {faixa_email.upper()}
            </td>
        </tr>
        <tr>
            <td style="padding: 28px 24px;">
                {bloco_titulo}
                {conteudo_html}
                {botao_html}

                <!-- Bloco de engajamento no Google -->
                <div style="background-color: #f8f9fa; border: 1px solid #e2e8f0; border-radius: 6px; padding: 16px; text-align: center; margin-top: 26px;">
                    <p style="margin: 0 0 10px 0; font-size: 13px; color: #333333; line-height: 1.4;">
                        Acompanhe nossos bastidores políticos e apurações exclusivas também no Google:
                    </p>
                    <a href="https://profile.google/@blogdejamildo" target="_blank" style="display: inline-block; background-color: #024796; color: #ffffff; padding: 9px 20px; border-radius: 20px; text-decoration: none; font-weight: bold; font-size: 12px; border: 1px solid #013774;">
                        Seguir o Blog de Jamildo no Google &rarr;
                    </a>
                </div>
            </td>
        </tr>
        <tr>
            <td style="background-color: #f7f8fa; padding: 18px 24px; text-align: center; border-top: 1px solid #eeeeee;">
                <p style="font-size: 12px; color: #777777; margin: 0; line-height: 1.4;">
                    Curadoria de notícias produzida pela redação do <strong>Jamildo.com</strong>.
                </p>
                <p style="font-size: 11px; color: #888888; margin: 10px 0 0 0; line-height: 1.4;">
                    Não deseja mais receber nossos e-mails?
                    <a href="__LINK_DESCADASTRO__" style="color: #024796; text-decoration: underline;">
                        Cancelar inscrição
                    </a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""


def construir_estrutura_html(noticias, origem_texto, recado=None):
    """Monta o e-mail responsivo nas cores Azul (#024796) e Laranja (#f83d03)."""
    destaque = noticias[0]
    secundarias = noticias[1:]

    bloco_recado = ""
    if recado and recado.get("texto"):
        botao_recado = ""
        if recado.get("link"):
            botao_recado = f"""
            <a href="{recado['link']}" target="_blank" style="display: inline-block; background-color: #f83d03; color: #ffffff; padding: 10px 20px; border-radius: 4px; text-decoration: none; font-weight: bold; font-size: 13px; margin-top: 12px;">
                Acessar material especial &rarr;
            </a>
            """
        titulo_recado = recado.get("titulo") or "Recado da Redação"
        texto_recado_html = converter_markdown_para_html(recado["texto"])
        bloco_recado = f"""
        <div style="background-color: #fff5f2; border: 2px solid #f83d03; border-radius: 6px; padding: 18px; margin-bottom: 24px; text-align: center;">
            <h3 style="margin: 0 0 10px 0; font-size: 18px; color: #024796;">
                {titulo_recado}
            </h3>
            <div style="text-align: left;">
                {texto_recado_html}
            </div>
            {botao_recado}
        </div>
        """

    url_destaque_utm = aplicar_utm(destaque["url"])

    blocos_secundarios = ""
    for idx, item in enumerate(secundarias, start=2):
        url_secundaria_utm = aplicar_utm(item["url"])
        html_foto = ""
        if item["imagem"]:
            html_foto = f"""
            <td width="130" valign="top" style="padding-right: 15px;">
                <a href="{url_secundaria_utm}" target="_blank">
                    <img src="{item['imagem']}" alt="{item['titulo']}" width="130" style="width: 100%; max-width: 130px; height: auto; border-radius: 4px; display: block;">
                </a>
            </td>
            """

        blocos_secundarios += f"""
        <table border="0" cellpadding="0" cellspacing="0" width="100%" style="margin-bottom: 20px; border-bottom: 1px solid #eeeeee; padding-bottom: 16px;">
            <tr>
                {html_foto}
                <td valign="top">
                    <span style="font-size: 11px; font-weight: bold; color: #f83d03; text-transform: uppercase;">Top {idx} &bull; {item['origem_label']}</span>
                    <h3 style="margin: 4px 0 6px 0; font-size: 16px; line-height: 1.35;">
                        <a href="{url_secundaria_utm}" target="_blank" style="color: #024796; text-decoration: none; font-weight: bold;">
                            {item['titulo']}
                        </a>
                    </h3>
                    <p style="margin: 0; font-size: 13px; line-height: 1.4; color: #555555;">
                        {item['linha_fina']}
                    </p>
                </td>
            </tr>
        </table>
        """

    foto_capa = ""
    if destaque["imagem"]:
        foto_capa = f"""
        <div style="margin-bottom: 14px;">
            <a href="{url_destaque_utm}" target="_blank">
                <img src="{destaque['imagem']}" alt="{destaque['titulo']}" width="552" style="width: 100%; max-width: 552px; height: auto; border-radius: 6px; display: block;">
            </a>
        </div>
        """

    secao_secundarias = ""
    if blocos_secundarios:
        secao_secundarias = f"""
                <h4 style="color: #024796; border-bottom: 2px solid #024796; padding-bottom: 6px; margin: 0 0 20px 0; font-size: 14px; text-transform: uppercase;">
                    Outros destaques editoriais
                </h4>

                {blocos_secundarios}
        """

    return f"""<!DOCTYPE html>
<html lang="pt-br">
<head><meta charset="utf-8"></head>
<body style="margin: 0; padding: 25px 0; background-color: #f0f2f5; font-family: Arial, Helvetica, sans-serif;">
    <table align="center" border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; background-color: #ffffff; border-radius: 8px; overflow: hidden; border: 1px solid #e0e0e0;">
        <tr>
            <td align="center" style="background-color: #024796; padding: 22px;">
                <img src="https://jamildo.com/media/uploads/brancologojamildo_6xe6mA0.png" alt="Jamildo.com" width="180" style="display: block; max-width: 180px;">
            </td>
        </tr>
        <tr>
            <td style="background-color: #f83d03; padding: 6px 20px; text-align: center; color: #ffffff; font-size: 12px; font-weight: bold; letter-spacing: 0.5px;">
                {origem_texto.upper()}
            </td>
        </tr>
        <tr>
            <td style="padding: 24px;">
                {bloco_recado}
                <div style="border: 2px solid #024796; border-radius: 6px; padding: 16px; margin-bottom: 26px; background-color: #ffffff;">
                    {foto_capa}
                    <span style="background-color: #f83d03; color: #ffffff; padding: 3px 8px; font-size: 11px; font-weight: bold; border-radius: 3px; text-transform: uppercase;">
                        #1 Destaque &bull; {destaque['origem_label']}
                    </span>
                    <h2 style="margin: 10px 0 8px 0; font-size: 19px; line-height: 1.3;">
                        <a href="{url_destaque_utm}" target="_blank" style="color: #024796; text-decoration: none; font-weight: bold;">
                            {destaque['titulo']}
                        </a>
                    </h2>
                    <p style="margin: 0 0 14px 0; font-size: 14px; line-height: 1.45; color: #444444;">
                        {destaque['linha_fina']}
                    </p>
                    <a href="{url_destaque_utm}" target="_blank" style="display: inline-block; background-color: #024796; color: #ffffff; padding: 9px 16px; border-radius: 4px; text-decoration: none; font-weight: bold; font-size: 13px;">
                        Acessar reportagem completa &rarr;
                    </a>
                </div>

                {secao_secundarias}

                <!-- Bloco de engajamento no Google -->
                <div style="background-color: #f8f9fa; border: 1px solid #e2e8f0; border-radius: 6px; padding: 16px; text-align: center; margin-top: 15px; margin-bottom: 10px;">
                    <p style="margin: 0 0 10px 0; font-size: 13px; color: #333333; line-height: 1.4;">
                        Acompanhe nossos bastidores políticos e apurações exclusivas também no Google:
                    </p>
                    <a href="https://profile.google/@blogdejamildo" target="_blank" style="display: inline-block; background-color: #024796; color: #ffffff; padding: 9px 20px; border-radius: 20px; text-decoration: none; font-weight: bold; font-size: 12px; border: 1px solid #013774;">
                        Seguir o Blog de Jamildo no Google &rarr;
                    </a>
                </div>
            </td>
        </tr>
        <tr>
            <td style="background-color: #f7f8fa; padding: 18px 24px; text-align: center; border-top: 1px solid #eeeeee;">
                <p style="font-size: 12px; color: #777777; margin: 0; line-height: 1.4;">
                    Curadoria de notícias produzida pela redação do <strong>Jamildo.com</strong>.
                </p>
                <p style="font-size: 11px; color: #888888; margin: 10px 0 0 0; line-height: 1.4;">
                    Não deseja mais receber nossos e-mails?
                    <a href="__LINK_DESCADASTRO__" style="color: #024796; text-decoration: underline;">
                        Cancelar inscrição
                    </a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""


def processar_envio():
    override = ler_override_do_dia()
    acao = override.get("acao", "auto") if override else os.getenv("INPUT_MODO", "auto")

    if acao == "pausar":
        print(f"Envio de hoje pausado pelo arquivo temporário {nome_arquivo_override_hoje()}. Abortando.")
        return

    recado = None
    if override and override.get("texto") and acao in ("recado", "links"):
        recado = {
            "titulo": override.get("titulo", "").strip(),
            "texto": override.get("texto", "").strip(),
            "link": override.get("link", "").strip(),
        }

    assunto_custom = override.get("assunto", "").strip() if override else ""

    if acao == "texto":
        texto_md = override.get("texto", "").strip()
        if not texto_md:
            print("Ação 'texto' definida no JSON, mas o campo 'texto' está vazio. Abortando.")
            return
        print("Modo Texto Livre: pulando GA4 e feed, gerando edição em Markdown.")
        html_email = construir_html_texto_livre(
            texto_md,
            faixa_email="Giro Diário · Mensagem Especial",
            titulo=override.get("titulo", "").strip(),
            link=override.get("link", "").strip(),
        )
        assunto_email = assunto_custom or obter_titulo_newsletter()
    else:
        noticias_finais = []
        urls_usadas = set()
        links_json = override.get("links", []) if override else []
        links_env = os.getenv("INPUT_LINKS", "")

        modo_manual = False
        if acao == "links" and links_json:
            modo_manual = True
            urls_alvo = [u.strip() for u in links_json if u.strip()][:5]
            print("Modo Links Manuais (JSON): pulando GA4 e feed.")
            for url in urls_alvo:
                materia = extrair_metadados_materia(url, limite_dias=30)
                if materia["titulo"]:
                    materia["origem_label"] = "Seleção Manual"
                    noticias_finais.append(materia)
                    urls_usadas.add(materia["url"])
            faixa_email = "Giro Diário · Seleção da Redação"
        elif acao == "manual" and links_env:
            modo_manual = True
            print("Modo Manual: processando links fornecidos via disparador.")
            urls_alvo = [u.strip() for u in links_env.split(",") if u.strip()][:5]
            for url in urls_alvo:
                materia = extrair_metadados_materia(url, limite_dias=30)
                if materia["titulo"]:
                    materia["origem_label"] = "Seleção Manual"
                    noticias_finais.append(materia)
                    urls_usadas.add(materia["url"])
            faixa_email = "Giro Diário · Seleção da Redação"
        else:
            print("Modo Automático: buscando do GA4 com trava estrita de frescor (apenas hoje)...")
            candidatas_ga4 = consultar_mais_lidas_ga4()

            for url in candidatas_ga4:
                materia = extrair_metadados_materia(url, limite_dias=0)
                if materia["valida"] and url not in urls_usadas:
                    materia["origem_label"] = "Mais Lida"
                    noticias_finais.append(materia)
                    urls_usadas.add(url)
                    print(f"GA4 -> {materia['titulo']}")
                if len(noticias_finais) == 5:
                    break

            total_ga4 = len(noticias_finais)

            # Se o GA4 tiver menos de 5 por conta de delay, completa com as últimas publicadas hoje
            if len(noticias_finais) < 5:
                faltam = 5 - len(noticias_finais)
                print(f"GA4 forneceu {total_ga4} matérias de hoje. Completando {faltam} do Feed do portal...")
                urls_feed = obter_ultimas_noticias_portal()

                for url in urls_feed:
                    if url in urls_usadas:
                        continue
                    materia = extrair_metadados_materia(url, limite_dias=0)
                    if materia["valida"]:
                        materia["origem_label"] = "Últimas Notícias"
                        noticias_finais.append(materia)
                        urls_usadas.add(url)
                        print(f"Feed -> {materia['titulo']}")
                    if len(noticias_finais) == 5:
                        break

            if total_ga4 >= 5:
                faixa_email = "Giro Diário · As 5 Notícias Mais Lidas"
            elif total_ga4 > 0:
                faixa_email = "Giro Diário · Mais Lidas e Destaques de Hoje"
            else:
                faixa_email = "Giro Diário · As Principais Notícias de Hoje"

        if modo_manual:
            if len(noticias_finais) < 1:
                print("Nenhum link manual válido encontrado. Abortando.")
                return
        elif len(noticias_finais) < 5:
            print(f"Quantidade insuficiente ({len(noticias_finais)} notícias de hoje). Abortando.")
            return

        html_email = construir_estrutura_html(noticias_finais, faixa_email, recado=recado)
        assunto_email = assunto_custom or obter_titulo_newsletter()

    # Trava opcional para testes locais (em produção fica desligada: default "0")
    if os.getenv("MODO_TESTE_LOCAL", "0") == "1":
        html_preview = html_email.replace("__LINK_DESCADASTRO__", gerar_link_descadastro(EMAIL_REMETENTE))
        with open("preview_newsletter.html", "w", encoding="utf-8") as f:
            f.write(html_preview)
        print("MODO TESTE LOCAL ATIVO: Nenhum e-mail foi enviado.")
        print(f"Assunto: {assunto_email}")
        print("Prévia salva em: preview_newsletter.html")
        return

    lista_inscritos = carregar_inscritos_google_sheets()

    if not lista_inscritos:
        print("Nenhum inscrito na planilha. Abortando.")
        return

    total_inscritos = len(lista_inscritos)
    print(f"Disparando newsletter para {total_inscritos} assinante(s)...")
    try:
        with smtplib.SMTP("smtp-relay.brevo.com", 587, timeout=25) as servidor:
            servidor.ehlo()
            servidor.starttls()
            servidor.ehlo()
            servidor.login(BREVO_SMTP_LOGIN, BREVO_SMTP_KEY)

            for idx, email_leitor in enumerate(lista_inscritos, start=1):
                html_individual = html_email.replace("__LINK_DESCADASTRO__", gerar_link_descadastro(email_leitor))
                mensagem = MIMEMultipart("alternative")
                mensagem["Subject"] = assunto_email
                mensagem["From"] = f"Jamildo.com <{EMAIL_REMETENTE}>"
                mensagem["To"] = email_leitor
                mensagem["Reply-To"] = "jamildo.com@gmail.com"
                mensagem.attach(MIMEText(html_individual, "html"))

                servidor.sendmail(EMAIL_REMETENTE, email_leitor, mensagem.as_string())
                print(f"[{idx}/{total_inscritos}] Mensagem enviada com sucesso.")

        print("Ciclo finalizado com sucesso via Brevo.")
    except Exception as e:
        print(f"Erro no envio SMTP: {e}")


if __name__ == "__main__":
    processar_envio()
