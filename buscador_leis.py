#!/usr/bin/env python3
"""Buscador de leis brasileiras (uso pessoal). Fonte: github.com/ctresb/leis
Uso:  python buscador_leis.py              abre o buscador no navegador
      python buscador_leis.py atualizar    baixa os textos de novo
"""
import html, json, os, re, sqlite3, sys, time, urllib.error, urllib.request, webbrowser
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PASTA = Path(__file__).resolve().parent
BANCO = PASTA / "leis.db"
RAW = "https://raw.githubusercontent.com/ctresb/leis/main/"
NORMAS = {  # nome exibido: caminho no repositório (acrescente outras aqui)
    "Constituição Federal": "constituicao.md",
    "Código Civil": "federal/leis-ordinarias/2002/lei-10406-2002-01-10.md",
    "Código de Processo Civil": "federal/leis-ordinarias/2015/lei-13105-2015-03-16.md",
    "Código Penal": "federal/decretos-lei/1940/del-2848-1940-12-07.md",
    "Código de Processo Penal": "federal/decretos-lei/1941/del-3689-1941-10-03.md",
    "Código Tributário Nacional": "federal/leis-ordinarias/1966/lei-5172-1966-10-25.md",
    "CLT": "federal/decretos-lei/1943/del-5452-1943-05-01.md",
    "Código de Defesa do Consumidor": "federal/leis-ordinarias/1990/lei-8078-1990-09-11.md",
}
ARTIGO = re.compile(r"^\**Art\.?\s*(\d+(?:\.\d{3})*)\s*[ºo°]?(?:-([A-Z]{1,2})\b)?")

def separar(texto):
    """Divide o Markdown em (número do artigo, seção, texto)."""
    if texto.startswith("---"):
        texto = texto.split("---", 2)[2]
    secao, num, bloco = "", None, []
    for linha in texto.splitlines() + ["## fim"]:
        achou = ARTIGO.match(linha)
        titulo = linha.startswith("#")
        if achou or titulo:
            if num:
                yield num, secao, "\n".join(bloco).strip()
            num, bloco = None, []
        if titulo:
            secao = linha.lstrip("# ").strip()
        elif achou:
            num = achou[1].replace(".", "") + (f"-{achou[2]}" if achou[2] else "")
        if num:
            bloco.append(linha.replace("**", ""))

def atualizar():
    novo = PASTA / "leis.tmp"
    novo.unlink(missing_ok=True)
    db = sqlite3.connect(novo)
    db.execute("CREATE VIRTUAL TABLE art USING fts5(norma UNINDEXED, num UNINDEXED,"
               " secao, texto, caminho UNINDEXED, tokenize='unicode61 remove_diacritics 2')")
    db.execute("CREATE TABLE info(baixado TEXT)")
    for nome, caminho in NORMAS.items():
        print("Baixando", nome, "...", flush=True)
        with urllib.request.urlopen(RAW + caminho, timeout=60) as r:
            partes = list(separar(r.read().decode("utf-8")))
        if not partes:
            sys.exit(f"Nenhum artigo encontrado em {nome}. O formato pode ter mudado.")
        db.executemany("INSERT INTO art VALUES(?,?,?,?,?)",
                       [(nome, n, s, t, caminho) for n, s, t in partes])
        print(f"  {len(partes)} artigos")
    db.execute("INSERT INTO info VALUES(?)", (date.today().strftime("%d/%m/%Y"),))
    db.commit(); db.close()
    novo.replace(BANCO)

def buscar(q, norma):
    q = q.strip()
    filtro, args = (" AND norma = ?", [norma]) if norma else ("", [])
    artigo = re.fullmatch(r"(?:art\.?\s*)?(\d[\d.]*)\s*[ºo°]?(-[a-z]{1,2})?", q, re.I)
    if artigo:
        cond, ordem = "num = ?", "rowid"
        termo = artigo[1].replace(".", "") + (artigo[2] or "").upper()
    else:
        palavras = re.findall(r"\w+", q)
        if not palavras:
            return []
        cond, ordem = "art MATCH ?", "rank"
        termo = " ".join(f'"{p}"*' for p in palavras)
    db = sqlite3.connect(BANCO)
    linhas = db.execute(f"SELECT norma,num,secao,texto,caminho FROM art WHERE {cond}{filtro}"
                        f" ORDER BY {ordem} LIMIT 60", [termo] + args).fetchall()
    db.close()
    return [dict(zip(("norma", "num", "secao", "texto", "caminho"), l)) for l in linhas]

MODELOS = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]  # principal e reserva (camada gratuita)
ARQ_CHAVE = PASTA / "chave.txt"  # arquivo com só a chave (não vai para o GitHub)

def lerchave():
    bruto = ARQ_CHAVE.read_bytes()
    for cod in ("utf-8-sig", "utf-16"):  # o PowerShell às vezes grava em UTF-16
        try:
            texto = bruto.decode(cod)
            if texto.strip().isprintable():
                return texto.strip().strip('"\'').removeprefix("GEMINI_API_KEY=")
        except UnicodeError:
            pass
    return ""

def ia(instrucao, pergunta):
    chave = os.environ.get("GEMINI_API_KEY") or (
        lerchave() if ARQ_CHAVE.exists() else "")
    if not chave:
        raise RuntimeError("Crie o arquivo chave.txt ao lado do programa, contendo só a chave.")
    corpo = json.dumps({"system_instruction": {"parts": [{"text": instrucao}]},
                        "contents": [{"parts": [{"text": pergunta}]}]}).encode()
    ultimo = ""
    for modelo in MODELOS:
        for tentativa in range(3):
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                data=corpo, headers={"x-goog-api-key": chave, "content-type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    partes = json.load(r)["candidates"][0]["content"]["parts"]
                return "".join(x.get("text", "") for x in partes if not x.get("thought"))
            except urllib.error.HTTPError as e:
                try:
                    detalhe = json.load(e)["error"]["message"]
                except Exception:
                    detalhe = ""
                ultimo = f"HTTP {e.code} do Gemini ({modelo}): {detalhe}"
                if e.code in (500, 503, 504) and tentativa < 2:
                    time.sleep(2 * (tentativa + 1))   # sobrecarga: espera e tenta de novo
                    continue
                break  # 429, 404 etc.: passa para o modelo de reserva
    raise RuntimeError(ultimo + " — tente de novo em alguns minutos.")

def perguntar(pergunta, norma):
    # 1) a IA traduz a pergunta em termos jurídicos; 2) busca local; 3) responde só com os artigos
    termos = re.findall(r"\w{3,}", ia(
        "Responda só com até 8 palavras-chave jurídicas, separadas por espaço, "
        "para pesquisar na legislação brasileira.", pergunta))[:12]
    if not termos:
        return {"resposta": "Não consegui gerar termos de busca. Reformule a pergunta.", "artigos": []}
    filtro, args = (" AND norma = ?", [norma]) if norma else ("", [])
    db = sqlite3.connect(BANCO)
    linhas = db.execute("SELECT norma,num,secao,texto,caminho FROM art WHERE art MATCH ?"
                        + filtro + " ORDER BY rank LIMIT 15",
                        [" OR ".join(f'"{t}"*' for t in termos)] + args).fetchall()
    db.close()
    artigos = [dict(zip(("norma", "num", "secao", "texto", "caminho"), l)) for l in linhas]
    if not artigos:
        return {"resposta": "Nenhum artigo encontrado para essa pergunta.", "artigos": []}
    contexto = "\n\n".join(f"[{a['norma']}, art. {a['num']} | {a['secao']}]\n{a['texto'][:4000]}"
                           for a in artigos)
    resposta = ia(
        "Responda em português simples, usando somente os artigos fornecidos e citando norma e "
        "artigo. Se eles não bastarem, diga isso claramente. Não invente. Texto sem Markdown.",
        f"Artigos:\n{contexto}\n\nPergunta: {pergunta}")
    return {"resposta": resposta, "artigos": artigos}

PAGINA = """<!doctype html><html lang="pt-BR"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Buscador de leis</title>
<style>
:root{color-scheme:light dark;--fundo:#f3f6f5;--papel:#fff;--tinta:#16252b;--suave:#566970;--cor:#0f6657;--marca:#ffe58a}
@media(prefers-color-scheme:dark){:root{--fundo:#10191c;--papel:#172327;--tinta:#e3ecea;--suave:#9bb0b3;--cor:#62c7b2;--marca:#6b5a12}}
body{margin:0 auto;max-width:46rem;padding:1.5rem 1rem;background:var(--fundo);color:var(--tinta);font:1rem/1.6 system-ui,sans-serif}
h1{font:700 1.8rem Georgia,serif;margin:0 0 1rem}
form{display:flex;flex-wrap:wrap;gap:.5rem}
input,select,button{font:inherit;padding:.6rem;border:1px solid var(--suave);border-radius:6px;background:var(--papel);color:inherit}
input{flex:1 1 16rem}button{background:var(--cor);border-color:var(--cor);color:var(--fundo)}
article{background:var(--papel);border-left:4px solid var(--cor);padding:1rem 1.2rem;margin:1rem 0}
h2{font:700 1.1rem Georgia,serif;margin:0}small,#aviso{color:var(--suave)}
p{white-space:pre-wrap;font-family:Georgia,serif;overflow-wrap:anywhere}
a{color:var(--cor)}mark{background:var(--marca);color:inherit}
form{position:sticky;top:0;background:var(--fundo);padding:.5rem 0}
nav{display:flex;flex-wrap:wrap;gap:.4rem;margin-bottom:.8rem}
button{cursor:pointer;transition:transform .1s}button:active{transform:scale(.95)}
nav button{background:var(--papel);color:inherit;border-radius:99px;padding:.25rem .8rem;font-size:.9rem}
nav button.on{background:var(--cor);color:var(--fundo)}
article button{font-size:.85rem;padding:.2rem .7rem;margin-right:.6rem}
p.curto{max-height:8em;overflow:hidden;mask-image:linear-gradient(#000 60%,transparent)}
</style>
<h1>Buscador de leis</h1>
<form id="f"><input id="q" type="search" aria-label="Busca" placeholder="Digite palavras (usucapião) ou um artigo (121)" autofocus></form>
<nav id="n" aria-label="Filtrar por norma"><button class="on" data-n="">Todas</button>__OPCOES__</nav>
<button id="ia" type="button">Perguntar à IA</button>
<div id="aviso">Textos baixados em __DATA__. Confira sempre na fonte oficial.</div><main id="r"></main>
<script>
const $=i=>document.getElementById(i);
const el=(t,x)=>{const e=document.createElement(t);if(x)e.textContent=x;return e};
const sem=s=>s.normalize("NFD").replace(/[\\u0300-\\u036f]/g,"").toLowerCase();
function marcar(p,texto,termos){
  for(const w of texto.split(/([\\p{L}\\p{N}_]+)/u))
    p.append(termos.some(t=>sem(w).startsWith(t))?el("mark",w):w);
}
let norma="",espera,vez=0;
async function buscar(){
  const q=$("q").value.trim(),minha=++vez;
  if(!q){$("r").textContent="";return}
  try{
    const d=await (await fetch("/buscar?"+new URLSearchParams({q,n:norma}))).json();
    if(minha!==vez)return;
    $("r").textContent=d.length?d.length+" resultado(s)"+(d.length==60?" (limite; refine a busca)":""):"Nada encontrado. Tente menos palavras ou outra norma.";
    const termos=/^(art\\.?\\s*)?\\d/i.test(q)?[]:sem(q).match(/\\w+/g)||[];
    for(const a of d){
      const c=el("article"),p=el("p"),l=el("a","Ver no GitHub"),copiar=el("button","Copiar artigo");
      l.href="https://github.com/ctresb/leis/blob/main/"+a.caminho;l.target="_blank";
      marcar(p,a.texto,termos);
      c.append(el("h2",a.norma+", art. "+a.num),el("small",a.secao),p);
      if(a.texto.length>500){
        p.className="curto";
        const ver=el("button","Mostrar tudo");
        ver.onclick=()=>ver.textContent=p.classList.toggle("curto")?"Mostrar tudo":"Recolher";
        c.append(ver);
      }
      copiar.onclick=()=>navigator.clipboard.writeText(a.norma+"\\n"+a.texto).then(()=>copiar.textContent="Copiado");
      c.append(copiar,l);$("r").append(c);
    }
  }catch{$("r").textContent="Sem resposta. Verifique se o programa ainda está aberto no terminal."}
}
function cartao(a){
  const c=el("article");c.append(el("h2",a.norma+", art. "+a.num),el("small",a.secao),el("p",a.texto));return c;
}
$("ia").onclick=async()=>{
  const q=$("q").value.trim();if(!q)return $("q").focus();
  clearTimeout(espera);const minha=++vez;
  $("ia").disabled=true;$("r").textContent="Consultando a IA…";
  try{
    const d=await (await fetch("/ia?"+new URLSearchParams({q,n:norma}))).json();
    if(minha!==vez)return;
    const c=el("article");c.append(el("h2","Resposta da IA (confira nos artigos)"),el("p",d.resposta));
    $("r").textContent="";$("r").append(c,...d.artigos.map(cartao));
  }catch{$("r").textContent="Sem resposta. Verifique o terminal."}
  finally{$("ia").disabled=false}
};
$("q").oninput=()=>{clearTimeout(espera);espera=setTimeout(buscar,250)};
$("f").onsubmit=e=>{e.preventDefault();buscar()};
$("n").onclick=e=>{
  const b=e.target.closest("button");if(!b)return;
  for(const x of $("n").children)x.classList.toggle("on",x===b);
  norma=b.dataset.n;buscar();
};
</script>"""

class Servidor(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/buscar":
            p = parse_qs(url.query)
            corpo = json.dumps(buscar(p.get("q", [""])[0], p.get("n", [""])[0]))
            tipo = "application/json"
        elif url.path == "/ia":
            p = parse_qs(url.query)
            try:
                dados = perguntar(p.get("q", [""])[0], p.get("n", [""])[0])
            except Exception as erro:
                dados = {"resposta": f"Erro: {erro}", "artigos": []}
            corpo, tipo = json.dumps(dados), "application/json"
        else:
            db = sqlite3.connect(BANCO)
            data = db.execute("SELECT baixado FROM info").fetchone()[0]
            db.close()
            opcoes = "".join(f'<button data-n="{html.escape(n)}">{html.escape(n)}</button>' for n in NORMAS)
            corpo = PAGINA.replace("__OPCOES__", opcoes).replace("__DATA__", data)
            tipo = "text/html"
        self.send_response(200)
        self.send_header("Content-Type", tipo + "; charset=utf-8")
        self.end_headers()
        self.wfile.write(corpo.encode("utf-8"))

    def log_message(self, *args):
        pass

if __name__ == "__main__":
    if "atualizar" in sys.argv or not BANCO.exists():
        atualizar()
    servidor = ThreadingHTTPServer(("127.0.0.1", 8000), Servidor)
    print("Aberto em http://127.0.0.1:8000  (Ctrl+C para encerrar)")
    webbrowser.open("http://127.0.0.1:8000")
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass