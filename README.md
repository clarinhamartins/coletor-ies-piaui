# Coletor de Portais das IES do Piauí (`coletor-ies-piaui`)

Monitor acadêmico em Python desenvolvido para a disciplina **Tópicos Especiais** (Unidade IV — Atividade 1), com foco na extração, validação e consolidação de notícias, editais e comunicados das três instituições públicas de ensino superior do Piauí:

- **UFPI:** `https://ufpi.br/`
- **UESPI:** `https://uespi.br/`
- **IFPI:** `https://www.ifpi.edu.br/noticias`

**Aluna:** Maria Clara Almeida Martins  
**Professor:** Maykol Sampaio

## Arquivos do Projeto
- `coletor_ies_piaui.py` — Coletor modular com governança `robots.txt` (`RobotFileParser`), pausa ética (`2s`), coleta estática (`HTTPX + BeautifulSoup4`), fallback dinâmico (`Selenium --headless=new` com `WebDriverWait`), validação `Pydantic v2` (`PublicacaoIES`), isolamento de falhas por portal e exportação JSON/CSV UTF-8.
- `test_coletor.py` — Suíte `pytest` offline com mocks cobrindo os 6 cenários (`CT-01` a `CT-06`).
- `requirements.txt` — Dependências do projeto (`httpx`, `beautifulsoup4`, `pydantic`, `selenium`, `pytest`).
- `ies_piaui_dados.json` e `ies_piaui_dados.csv` — Dados consolidados em UTF-8 (`indent=2` no JSON).
- `Relatorio_Coletor_IES_Piaui.pdf` — Relatório técnico atualizado com evidências de execução, testes e registros coletados.

## Como Executar

```powershell
# 1. Criar e ativar ambiente virtual
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Instalar dependências
pip install -r requirements.txt

# 3. Executar testes automatizados (offline, com mocks)
pytest -v

# 4. Executar coleta real nos portais
python coletor_ies_piaui.py
```
