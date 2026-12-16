from __future__ import annotations

import csv
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from pydantic import ValidationError

import coletor_ies_piaui as coletor


def _make_response(status_code: int, text: str, url: str = "https://exemplo.edu.br/") -> httpx.Response:
    request = httpx.Request("GET", url)
    return httpx.Response(status_code=status_code, text=text, request=request)


def test_ct01_coleta_multi_portal_titulo_limpo_e_url_absoluta(monkeypatch: pytest.MonkeyPatch) -> None:
    """CT-01: Coleta multi-portal com título limpo e URL absoluta."""
    monkeypatch.setattr(coletor.time, "sleep", lambda _: None)

    portais = [
        coletor.PortalConfig(
            ies="UFPI",
            url="https://ufpi.br/",
            seletor_item="div.text-overlay",
            seletor_link="h2 a",
            seletor_resumo="p",
            limite=1,
        ),
        coletor.PortalConfig(
            ies="IFPI",
            url="https://www.ifpi.edu.br/noticias",
            seletor_item=".tileItem",
            seletor_link="h2.tileHeadline a",
            limite=1,
        ),
    ]

    html_ufpi = """
    <html><body>
      <div class="text-overlay">
        <h2><a href="/noticias/edital-01">   Edital   UFPI 01/2026  \n  </a></h2>
        <p>  Resumo com espaços   extras </p>
      </div>
    </body></html>
    """
    html_ifpi = """
    <html><body>
      <div class="tileItem">
        <h2 class="tileHeadline"><a href="/noticias/processo-seletivo">  Processo Seletivo IFPI  </a></h2>
      </div>
    </body></html>
    """

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        if url.endswith("/robots.txt"):
            return _make_response(200, "User-agent: *\nAllow: /\n", url)
        if "ufpi.br" in url:
            return _make_response(200, html_ufpi, url)
        return _make_response(200, html_ifpi, url)

    mock_client = MagicMock(spec=httpx.Client)
    mock_client.get.side_effect = fake_get

    resultados = coletor.coletar_todos_portais(portais=portais, client=mock_client, rate_limit=0.0)

    assert len(resultados) == 2
    assert resultados[0].ies == "UFPI"
    assert resultados[0].titulo == "Edital UFPI 01/2026"
    assert str(resultados[0].url) == "https://ufpi.br/noticias/edital-01"
    assert resultados[0].resumo == "Resumo com espaços extras"

    assert resultados[1].ies == "IFPI"
    assert resultados[1].titulo == "Processo Seletivo IFPI"
    assert str(resultados[1].url) == "https://www.ifpi.edu.br/noticias/processo-seletivo"


def test_ct02_bloqueio_respeitado_quando_robots_txt_retorna_false(monkeypatch: pytest.MonkeyPatch) -> None:
    """CT-02: Bloqueio respeitado quando robots.txt retorna False."""
    monkeypatch.setattr(coletor.time, "sleep", lambda _: None)

    portal = coletor.PortalConfig(
        ies="UESPI",
        url="https://uespi.br/area-restrita",
        seletor_item="article",
        seletor_link="h2 a",
    )

    chamadas: list[str] = []

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        chamadas.append(url)
        if url.endswith("/robots.txt"):
            return _make_response(200, "User-agent: *\nDisallow: /area-restrita\n", url)
        raise AssertionError("Não deveria requisitar a URL alvo quando robots.txt proíbe.")

    mock_client = MagicMock(spec=httpx.Client)
    mock_client.get.side_effect = fake_get

    resultados = coletor.coletar_portal(portal=portal, client=mock_client, rate_limit=0.0)

    assert resultados == []
    assert chamadas == ["https://uespi.br/robots.txt"]


def test_ct03_resiliencia_falha_http_500_ou_timeout_nao_interrompe_outros(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CT-03: Resiliência a falha HTTP 500 / timeout em um portal sem quebrar os outros."""
    monkeypatch.setattr(coletor.time, "sleep", lambda _: None)

    portais = [
        coletor.PortalConfig(ies="UFPI", url="https://ufpi.br/", seletor_item="h2 a", seletor_link="a", limite=1),
        coletor.PortalConfig(ies="UESPI", url="https://uespi.br/", seletor_item="h2 a", seletor_link="a", limite=1),
        coletor.PortalConfig(
            ies="IFPI",
            url="https://www.ifpi.edu.br/noticias",
            seletor_item=".tileItem",
            seletor_link="h2 a",
            limite=1,
        ),
    ]

    html_ifpi = """
    <html><body>
      <div class="tileItem"><h2><a href="https://www.ifpi.edu.br/noticias/ok">Notícia IFPI OK</a></h2></div>
    </body></html>
    """

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        if url.endswith("/robots.txt"):
            return _make_response(200, "User-agent: *\nAllow: /\n", url)
        if "ufpi.br" in url:
            return _make_response(500, "Internal Server Error", url)
        if "uespi.br" in url:
            raise httpx.ReadTimeout("Timeout ao conectar na UESPI")
        return _make_response(200, html_ifpi, url)

    mock_client = MagicMock(spec=httpx.Client)
    mock_client.get.side_effect = fake_get

    resultados = coletor.coletar_todos_portais(portais=portais, client=mock_client, rate_limit=0.0)

    assert len(resultados) == 1
    assert resultados[0].ies == "IFPI"
    assert resultados[0].titulo == "Notícia IFPI OK"


def test_ct04_acionamento_fallback_selenium_quando_html_estatico_vazio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CT-04: Acionamento do fallback Selenium quando o HTML estático vier vazio."""
    monkeypatch.setattr(coletor.time, "sleep", lambda _: None)

    portal = coletor.PortalConfig(
        ies="UESPI",
        url="https://uespi.br/",
        seletor_item="article",
        seletor_link="h2 a",
    )

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        if url.endswith("/robots.txt"):
            return _make_response(200, "User-agent: *\nAllow: /\n", url)
        return _make_response(200, "<html><body><div id='app'></div></body></html>", url)

    mock_client = MagicMock(spec=httpx.Client)
    mock_client.get.side_effect = fake_get

    html_renderizado = """
    <html><body>
      <article><h2><a href="/edital-dinamico">Edital Renderizado via JS</a></h2></article>
    </body></html>
    """

    mock_driver = MagicMock()
    mock_driver.page_source = html_renderizado

    with patch("coletor_ies_piaui._criar_webdriver", return_value=mock_driver), patch(
        "coletor_ies_piaui.WebDriverWait"
    ) as mock_wait:
        mock_wait.return_value.until.return_value = [MagicMock()]
        resultados = coletor.coletar_portal(portal=portal, client=mock_client, rate_limit=0.0)

    assert len(resultados) == 1
    assert resultados[0].titulo == "Edital Renderizado via JS"
    assert str(resultados[0].url) == "https://uespi.br/edital-dinamico"
    mock_driver.quit.assert_called_once()


def test_ct05_validacao_schema_pydantic_e_exportacao_json_csv_utf8(tmp_path: Path) -> None:
    """CT-05: Validação de schema PublicacaoIES (rejeitando inválidos) e geração íntegra de .json e .csv em UTF-8."""
    with pytest.raises(ValidationError):
        coletor.PublicacaoIES(ies="UFPI", titulo="   ", url="https://ufpi.br/ok")

    with pytest.raises(ValidationError):
        coletor.PublicacaoIES(ies="UFPI", titulo="Título válido", url="url-invalida")

    with pytest.raises(ValidationError):
        coletor.PublicacaoIES(ies="IFPI", titulo="Sem URL", url="")

    pub = coletor.PublicacaoIES(
        ies="  IFPI  ",
        titulo="  Seleção de   Bolsistas — Campus Piauí  ",
        url="https://www.ifpi.edu.br/noticias/bolsistas",
        resumo="  Edital com acentuação: ação, edição, órgão.  ",
        data_publicacao=" 15/12/2026 ",
    )

    json_path = tmp_path / "ies_piaui_dados.json"
    csv_path = tmp_path / "ies_piaui_dados.csv"

    coletor.exportar_json([pub], json_path)
    coletor.exportar_csv([pub], csv_path)

    dados_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(dados_json) == 1
    assert dados_json[0]["ies"] == "IFPI"
    assert dados_json[0]["titulo"] == "Seleção de Bolsistas — Campus Piauí"
    assert dados_json[0]["url"] == "https://www.ifpi.edu.br/noticias/bolsistas"
    assert dados_json[0]["resumo"] == "Edital com acentuação: ação, edição, órgão."
    assert dados_json[0]["data_publicacao"] == "15/12/2026"

    with csv_path.open("r", encoding="utf-8", newline="") as f:
        linhas = list(csv.DictReader(f))
    assert len(linhas) == 1
    assert linhas[0]["ies"] == "IFPI"
    assert linhas[0]["titulo"] == "Seleção de Bolsistas — Campus Piauí"
    assert linhas[0]["url"] == "https://www.ifpi.edu.br/noticias/bolsistas"


def test_ct06_fallback_selenium_complementa_quando_coleta_estatica_parcial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CT-06: Fallback Selenium complementa registros até atingir o limite quando HTML estático traz menos itens."""
    monkeypatch.setattr(coletor.time, "sleep", lambda _: None)

    portal = coletor.PortalConfig(
        ies="UESPI",
        url="https://uespi.br/",
        seletor_item="article",
        seletor_link="h2 a",
        limite=3,
    )

    html_estatico = """
    <html><body>
      <article><h2><a href="https://uespi.br/n1">Notícia Estática 1</a></h2></article>
    </body></html>
    """
    html_dinamico = """
    <html><body>
      <article><h2><a href="https://uespi.br/n1">Notícia Estática 1</a></h2></article>
      <article><h2><a href="https://uespi.br/n2">Notícia Dinâmica 2</a></h2></article>
      <article><h2><a href="https://uespi.br/n3">Notícia Dinâmica 3</a></h2></article>
    </body></html>
    """

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        if url.endswith("/robots.txt"):
            return _make_response(200, "User-agent: *\nAllow: /\n", url)
        return _make_response(200, html_estatico, url)

    mock_client = MagicMock(spec=httpx.Client)
    mock_client.get.side_effect = fake_get

    mock_driver = MagicMock()
    mock_driver.page_source = html_dinamico

    with patch("coletor_ies_piaui._criar_webdriver", return_value=mock_driver), patch(
        "coletor_ies_piaui.WebDriverWait"
    ) as mock_wait:
        mock_wait.return_value.until.return_value = [MagicMock()]
        resultados = coletor.coletar_portal(portal=portal, client=mock_client, rate_limit=0.0)

    assert [r.titulo for r in resultados] == [
        "Notícia Estática 1",
        "Notícia Dinâmica 2",
        "Notícia Dinâmica 3",
    ]
    mock_driver.quit.assert_called_once()

