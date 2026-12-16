from __future__ import annotations

import csv
import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, HttpUrl, field_validator
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("coletor_ies_piaui")

USER_AGENT = "MonitorAcademicoPI/1.0 (+https://www.ifpi.edu.br; contato-academico@ifpi.edu.br)"
DEFAULT_TIMEOUT = 15.0
RATE_LIMIT_SECONDS = 2.0


def _normalizar_texto(valor: str) -> str:
    """Remove espaços extras nas extremidades e colapsa espaços internos."""
    return re.sub(r"\s+", " ", valor).strip()


class PublicacaoIES(BaseModel):
    """Modelo validado de uma publicação acadêmica (notícia, edital ou comunicado)."""

    ies: str
    titulo: str
    url: HttpUrl
    resumo: Optional[str] = None
    data_publicacao: Optional[str] = None

    @field_validator("ies", "titulo", mode="before")
    @classmethod
    def validar_texto_obrigatorio(cls, valor: object) -> str:
        if not isinstance(valor, str):
            raise ValueError("Campo textual obrigatório deve ser uma string.")
        limpo = _normalizar_texto(valor)
        if not limpo:
            raise ValueError("Campo textual obrigatório não pode ser vazio.")
        return limpo

    @field_validator("resumo", "data_publicacao", mode="before")
    @classmethod
    def validar_texto_opcional(cls, valor: object) -> Optional[str]:
        if valor is None:
            return None
        if not isinstance(valor, str):
            valor = str(valor)
        limpo = _normalizar_texto(valor)
        return limpo if limpo else None

    @field_validator("url", mode="before")
    @classmethod
    def validar_url_nao_vazia(cls, valor: object) -> str:
        if not isinstance(valor, str) or not valor.strip():
            raise ValueError("A URL da publicação não pode ser vazia.")
        return valor.strip()


@dataclass(frozen=True)
class PortalConfig:
    """Configuração de extração para um portal de IES."""

    ies: str
    url: str
    seletor_item: str
    seletor_link: str = "a"
    seletor_resumo: Optional[str] = None
    seletor_data: Optional[str] = None
    limite: int = 5


PORTAIS_IES: list[PortalConfig] = [
    PortalConfig(
        ies="UFPI",
        url="https://ufpi.br/",
        seletor_item="div.text-overlay",
        seletor_link="h2 a",
        seletor_resumo="p",
        limite=5,
    ),
    PortalConfig(
        ies="UESPI",
        url="https://uespi.br/",
        seletor_item="article",
        seletor_link="h2 a, h3 a, .eael-entry-title a, a",
        seletor_resumo=".eael-grid-post-excerpt p, p",
        seletor_data="time, .eael-posted-on",
        limite=5,
    ),
    PortalConfig(
        ies="IFPI",
        url="https://www.ifpi.edu.br/noticias",
        seletor_item=".tileItem",
        seletor_link="h2.tileHeadline a, .summary a, h2 a",
        seletor_resumo=".description, p",
        seletor_data=".documentByLine",
        limite=5,
    ),
]


def verificar_robots_txt(
    client: httpx.Client,
    url_alvo: str,
    user_agent: str = USER_AGENT,
    timeout: float = DEFAULT_TIMEOUT,
) -> bool:
    """Consulta /robots.txt com timeout explícito e verifica se a coleta é permitida."""
    parsed = urlparse(url_alvo)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"

    try:
        resposta = client.get(robots_url, timeout=timeout)
    except httpx.HTTPError as exc:
        logger.warning(
            "Não foi possível consultar %s (%s). Prosseguindo com cautela.",
            robots_url,
            exc,
        )
        return True

    if resposta.status_code == 404:
        logger.info("robots.txt ausente (404) em %s; coleta permitida por padrão.", robots_url)
        return True

    if resposta.status_code >= 400:
        logger.warning(
            "robots.txt retornou HTTP %s em %s; prosseguindo com cautela.",
            resposta.status_code,
            robots_url,
        )
        return True

    rp = RobotFileParser()
    rp.set_url(robots_url)
    rp.parse(resposta.text.splitlines())
    permitido = rp.can_fetch(user_agent, url_alvo)

    if permitido:
        logger.info("robots.txt PERMITIU coleta de %s para User-Agent '%s'.", url_alvo, user_agent)
    else:
        logger.warning("robots.txt BLOQUEOU coleta de %s para User-Agent '%s'.", url_alvo, user_agent)

    return permitido


def extrair_publicacoes_html(html: str, portal: PortalConfig) -> list[PublicacaoIES]:
    """Extrai e valida publicações de um documento HTML usando BeautifulSoup4."""
    soup = BeautifulSoup(html, "html.parser")
    elementos = soup.select(portal.seletor_item)

    publicacoes: list[PublicacaoIES] = []
    urls_vistas: set[str] = set()

    for item in elementos:
        if len(publicacoes) >= portal.limite:
            break

        link_el = item if item.name == "a" else item.select_one(portal.seletor_link)
        if link_el is None or not link_el.has_attr("href"):
            continue

        href = str(link_el["href"]).strip()
        titulo_bruto = link_el.get_text(" ", strip=True)
        if not href or not titulo_bruto:
            continue

        url_absoluta = urljoin(portal.url, href)
        if url_absoluta in urls_vistas:
            continue

        resumo: Optional[str] = None
        if portal.seletor_resumo:
            resumo_el = item.select_one(portal.seletor_resumo)
            if resumo_el is not None:
                resumo = resumo_el.get_text(" ", strip=True)

        data_pub: Optional[str] = None
        if portal.seletor_data:
            data_el = item.select_one(portal.seletor_data)
            if data_el is not None:
                data_pub = data_el.get_text(" ", strip=True)

        try:
            pub = PublicacaoIES(
                ies=portal.ies,
                titulo=titulo_bruto,
                url=url_absoluta,
                resumo=resumo,
                data_publicacao=data_pub,
            )
        except Exception as exc:
            logger.debug("Registro descartado na validação (%s): %s", portal.ies, exc)
            continue

        urls_vistas.add(str(pub.url))
        publicacoes.append(pub)

    return publicacoes


def _criar_webdriver(user_agent: str = USER_AGENT) -> webdriver.Chrome:
    """Instancia Chrome WebDriver em modo headless=new."""
    options = ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument(f"--user-agent={user_agent}")
    return webdriver.Chrome(options=options)


def coletar_com_selenium(
    portal: PortalConfig,
    user_agent: str = USER_AGENT,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[PublicacaoIES]:
    """Fallback dinâmico com Selenium WebDriver (--headless=new) e espera explícita."""
    logger.info("Acionando fallback Selenium para %s (%s).", portal.ies, portal.url)
    driver = _criar_webdriver(user_agent=user_agent)
    try:
        driver.get(portal.url)
        WebDriverWait(driver, timeout).until(
            EC.presence_of_all_elements_located((By.CSS_SELECTOR, portal.seletor_item))
        )
        return extrair_publicacoes_html(driver.page_source, portal)
    except (TimeoutException, WebDriverException) as exc:
        logger.error("Falha no fallback Selenium para %s: %s", portal.ies, exc)
        return []
    finally:
        driver.quit()


def coletar_portal(
    portal: PortalConfig,
    client: httpx.Client,
    rate_limit: float = RATE_LIMIT_SECONDS,
    fallback_fn: Callable[[PortalConfig], list[PublicacaoIES]] = coletar_com_selenium,
) -> list[PublicacaoIES]:
    """Coleta publicações de um único portal com governança robots.txt, rate limit e fallback."""
    try:
        if not verificar_robots_txt(client, portal.url):
            return []

        if rate_limit > 0:
            time.sleep(rate_limit)

        try:
            resposta = client.get(portal.url, timeout=DEFAULT_TIMEOUT)
            resposta.raise_for_status()
            publicacoes = extrair_publicacoes_html(resposta.text, portal)
        except httpx.ConnectError as exc:
            if "CERTIFICATE_VERIFY_FAILED" not in str(exc):
                raise
            logger.warning(
                "Cadeia SSL incompleta no cliente estático para %s; acionando fallback Selenium com validação do navegador.",
                portal.ies,
            )
            publicacoes = fallback_fn(portal)

        if len(publicacoes) < portal.limite:
            logger.info(
                "Coleta estática retornou %d/%d registros em %s; acionando fallback dinâmico.",
                len(publicacoes),
                portal.limite,
                portal.ies,
            )
            extras = fallback_fn(portal)
            urls_existentes = {str(p.url) for p in publicacoes}
            for item in extras:
                if len(publicacoes) >= portal.limite:
                    break
                if str(item.url) not in urls_existentes:
                    urls_existentes.add(str(item.url))
                    publicacoes.append(item)

        logger.info("Portal %s: %d publicação(ões) válida(s) coletada(s).", portal.ies, len(publicacoes))
        return publicacoes
    except httpx.HTTPStatusError as exc:
        logger.error(
            "Erro HTTP %s ao coletar %s (%s). Isolando falha.",
            exc.response.status_code,
            portal.ies,
            portal.url,
        )
    except httpx.HTTPError as exc:
        logger.error("Erro de rede/timeout ao coletar %s (%s): %s", portal.ies, portal.url, exc)
    except Exception as exc:
        logger.exception("Erro inesperado ao coletar %s (%s): %s", portal.ies, portal.url, exc)

    return []


def coletar_todos_portais(
    portais: list[PortalConfig] = PORTAIS_IES,
    client: Optional[httpx.Client] = None,
    rate_limit: float = RATE_LIMIT_SECONDS,
) -> list[PublicacaoIES]:
    """Consolida a coleta de todos os portais configurados sem interromper em falhas individuais."""
    consolidado: list[PublicacaoIES] = []

    if client is not None:
        for portal in portais:
            consolidado.extend(coletar_portal(portal, client=client, rate_limit=rate_limit))
        return consolidado

    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(
        timeout=DEFAULT_TIMEOUT,
        follow_redirects=True,
        headers=headers,
    ) as novo_client:
        for portal in portais:
            consolidado.extend(coletar_portal(portal, client=novo_client, rate_limit=rate_limit))

    return consolidado


def exportar_json(
    publicacoes: list[PublicacaoIES],
    caminho: Path | str = "ies_piaui_dados.json",
) -> Path:
    """Exporta as publicações validadas para JSON UTF-8 formatado."""
    destino = Path(caminho)
    dados = [pub.model_dump(mode="json") for pub in publicacoes]
    destino.write_text(
        json.dumps(dados, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info("JSON exportado para %s (%d registros).", destino, len(dados))
    return destino


def exportar_csv(
    publicacoes: list[PublicacaoIES],
    caminho: Path | str = "ies_piaui_dados.csv",
) -> Path:
    """Exporta as publicações validadas para CSV UTF-8 com cabeçalho padrão."""
    destino = Path(caminho)
    colunas = ["ies", "titulo", "url", "resumo", "data_publicacao"]

    with destino.open("w", encoding="utf-8", newline="") as arquivo:
        writer = csv.DictWriter(arquivo, fieldnames=colunas)
        writer.writeheader()
        for pub in publicacoes:
            writer.writerow(pub.model_dump(mode="json"))

    logger.info("CSV exportado para %s (%d registros).", destino, len(publicacoes))
    return destino


def main() -> None:
    """Executa a coleta nos portais das IES do Piauí e gera os arquivos JSON e CSV."""
    base_dir = Path(__file__).resolve().parent
    publicacoes = coletar_todos_portais()
    exportar_json(publicacoes, base_dir / "ies_piaui_dados.json")
    exportar_csv(publicacoes, base_dir / "ies_piaui_dados.csv")
    logger.info("Coleta finalizada com %d registro(s) consolidado(s).", len(publicacoes))


if __name__ == "__main__":
    main()
