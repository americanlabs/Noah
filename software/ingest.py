import os, re, requests
from pypdf import PdfReader                      # chromadb is imported by build(): the PDF
                                                 # library (library.py) reuses this file's
                                                 # chunking without needing it

LIBRARY = os.path.expanduser("~/emergency-library")
DB_PATH = os.path.expanduser("~/emergency-db")
OLLAMA = "http://localhost:11434"
CHUNK_SIZE = 900
OVERLAP = 150

_OBSOLETE = re.compile(
    r"(make|force|help|get) (him|her|them|the (person|child|baby|patient|kid|victim)"
    r"|a (person|child|baby)) (to )?(vomit|throw up)"
    r"|induce (vomiting|emesis)|to cause vomiting when"
    r"|(?:give|giving|gave|use|using|used|administer|administering|take|taking|took|with|dose of|doses of)\b[^.;]{0,40}?\bipecac"
    r"|\bipecac(?:\s+syrup)?\s*(?::|\d|should\b|must\b|can\b|may\b|will\b|is\b)(?!\s*(?:no longer|not|never|dangerous|outdated|obsolete|harmful|unsafe|contraindicated)\b)"
    r"|loosen the (tie|tourniquet) for a moment|let the blood circulate"
    r"|heel of your lower hand on (his|her|the) belly", re.I)
# A negation only exempts the phrase when it GOVERNS it. The scope rules live in
# safety.NEG_ATTACHED so all three filters agree: "do not give salt water or
# induce vomiting" is exempt, "loosen it every 15 minutes but never leave it
# off" is not.
from safety import NEG_ATTACHED as _OBSOLETE_NEG
import retrieval
retrieval.local_only()                           # ollama is local: never via a proxy


def _is_obsolete(chunk):
    """Obsolete doctrine (emesis, tourniquet-loosening) stated as an instruction.
    Negated forms ('do NOT induce vomiting') are the CORRECT advice and must
    survive, but only a negation attached to the phrase itself counts."""
    for sent in re.split(r"(?<=[.!?\n])", chunk):
        for m in _OBSOLETE.finditer(sent):
            if not _OBSOLETE_NEG.search(sent[:m.start()]):
                return True
    return False


def read_document(path):
    if path.lower().endswith(".pdf"):
        reader = PdfReader(path)
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    if path.lower().endswith(".txt"):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    return None

def chunk_text(text, min_len=100):
    """Pieces of about CHUNK_SIZE characters, cut at a line break where one
    is near, overlapping by OVERLAP. Pieces of min_len characters or less
    are dropped (headers, page numbers)."""
    chunks = []
    start = 0
    while start < len(text):
        end = start + CHUNK_SIZE
        cut = text.rfind("\n", start + CHUNK_SIZE - 200, end)
        if cut == -1 or cut <= start:
            cut = end
        chunk = text[start:cut].strip()
        if len(chunk) > min_len:
            chunks.append(chunk)
        start = max(cut - OVERLAP, start + 1)
    return chunks

def embed_model():
    """The search model to build with: NOAH_EMBED_MODEL, else the one
    embedding model installed in ollama, else the model the existing indexes
    were built with. It is recorded in the index, so Noah always searches
    with the model the index was built with, whatever chat model is chosen."""
    import models
    try:
        name = models.embedding_model()
    except models.ModelError as e:
        raise SystemExit(str(e.detail))
    return name or retrieval.LEGACY_EMBED_MODEL


EMBED_MODEL = None                                   # set by build()


def embed(texts):
    r = requests.post(f"{OLLAMA}/api/embed",
                      json={"model": EMBED_MODEL or embed_model(), "input": texts},
                      timeout=(10, 300))
    r.raise_for_status()
    return r.json()["embeddings"]


def build():
    """Build the index into a NEW collection and swap it in only when every
    file is embedded. The old code deleted the live index first, so a failure
    halfway (ollama stopped, out of memory) left a partial index that Noah
    then loaded without a word; now the old index stays until the new one
    is complete."""
    import chromadb
    global EMBED_MODEL
    EMBED_MODEL = embed_model()
    print(f"Embedding with {EMBED_MODEL}")
    client = chromadb.PersistentClient(path=DB_PATH)
    try:
        client.delete_collection("emergency_new")    # leftover of a failed run
    except Exception:
        pass
    col = client.create_collection("emergency_new", metadata={"embed_model": EMBED_MODEL})
    total = _fill(col)
    if total == 0:
        client.delete_collection("emergency_new")
        raise SystemExit("No chunks were built, the existing index is unchanged.")
    try:
        client.delete_collection("emergency")
    except Exception:
        pass
    col.modify(name="emergency")
    print(f"\nDone. {total} chunks indexed into {DB_PATH}")


def _fill(col):
    total = 0
    for fname in sorted(os.listdir(LIBRARY)):
        path = os.path.join(LIBRARY, fname)
        if not os.path.isfile(path):
            continue
        try:
            text = read_document(path)
        except Exception as e:                       # one bad PDF must not abort the build
            print(f"SKIP {fname} (unreadable: {e})")
            continue
        if not text or len(text) < 500:
            print(f"SKIP {fname} (no usable text)")
            continue
        chunks = chunk_text(text)
        if "IFRC" not in fname:
            kept = [c for c in chunks if not _is_obsolete(c)]
            if len(kept) != len(chunks):
                print(f"  BLOCKED {len(chunks)-len(kept)} obsolete-doctrine chunks from {fname}")
            chunks = kept
        print(f"{fname}: {len(chunks)} chunks, embedding...")
        for i in range(0, len(chunks), 16):
            batch = chunks[i:i+16]
            vectors = embed(batch)
            ids = [f"{fname}-{i+j}" for j in range(len(batch))]
            metas = [{"source": fname} for _ in batch]
            col.add(ids=ids, embeddings=vectors, documents=batch, metadatas=metas)
            print(f"  {min(i+16, len(chunks))}/{len(chunks)}")
        total += len(chunks)
    return total


if __name__ == "__main__":
    build()
