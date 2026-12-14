"""
Importa el texto de un contrato que ya existe (Word .docx, PDF o .txt) al editor de plantillas.

El resultado sale con el formato del editor (# título, ## cláusula, **negrita**, | tabla |), listo para revisar y
para poner los datos del empleado con «Insertar dato». No se guarda nada: el texto se carga en el editor.
"""
import io
import re
import zipfile
from xml.etree import ElementTree

from pypdf import PdfReader

TAMANO_MAXIMO = 10 * 1024 * 1024        # lo que se acepta subir
XML_MAXIMO = 20 * 1024 * 1024           # document.xml descomprimido (evita archivos «bomba»)
MAX_PAGINAS_PDF = 60
EXTENSIONES = (".docx", ".pdf", ".txt")

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class ArchivoIlegible(Exception):
    """El archivo no se pudo leer; el mensaje se muestra tal cual al usuario."""


def texto_de_archivo(archivo, nombre: str) -> str:
    """Texto con formato del editor a partir del archivo subido. Lanza ArchivoIlegible con un mensaje claro."""
    extension = ("." + nombre.rsplit(".", 1)[-1].lower()) if "." in nombre else ""
    if extension == ".doc":
        raise ArchivoIlegible("Los .doc antiguos no se pueden leer: ábralo en Word y guárdelo como .docx o PDF.")
    if extension not in EXTENSIONES:
        raise ArchivoIlegible("Suba un archivo de Word (.docx), PDF o texto (.txt).")
    if archivo.size > TAMANO_MAXIMO:
        raise ArchivoIlegible("El archivo pesa más de 10 MB.")
    datos = archivo.read()
    if extension == ".docx":
        texto = _de_docx(datos)
    elif extension == ".pdf":
        texto = _de_pdf(datos)
    else:
        texto = _de_txt(datos)
    texto = re.sub(r"\n{3,}", "\n\n", texto.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not texto:
        raise ArchivoIlegible("El archivo no tiene texto que se pueda copiar (¿es una imagen escaneada?).")
    return texto


# --------------------------------------------------------------------------- Word (.docx)
def _activo(propiedades, etiqueta: str) -> bool:
    """<w:b/> o <w:b w:val="true"/> encienden el formato; w:val="0"/"false" lo apagan."""
    nodo = propiedades.find(W + etiqueta) if propiedades is not None else None
    return nodo is not None and nodo.get(W + "val", "true").lower() not in ("0", "false", "none")


def _texto_de_runs(parrafo) -> str:
    """Texto del párrafo con **negrita** donde el Word la tiene (los tramos seguidos en negrita se unen)."""
    tramos: list[list] = []  # [texto, negrita]
    for run in parrafo.iter(W + "r"):
        negrita = _activo(run.find(W + "rPr"), "b")
        partes = []
        for nodo in run:
            if nodo.tag == W + "t":
                partes.append(nodo.text or "")
            elif nodo.tag == W + "tab":
                partes.append(" ")
            elif nodo.tag in (W + "br", W + "cr"):
                partes.append("\n")
        texto = "".join(partes)
        if not texto:
            continue
        if tramos and tramos[-1][1] == negrita:
            tramos[-1][0] += texto
        else:
            tramos.append([texto, negrita])
    salida = []
    for texto, negrita in tramos:
        if negrita and texto.strip():
            # Los espacios quedan fuera de los ** para que el editor reconozca la negrita.
            inicio, fin = len(texto) - len(texto.lstrip()), len(texto.rstrip())
            texto = f"{texto[:inicio]}**{texto[inicio:fin]}**{texto[fin:]}"
        salida.append(texto)
    return "".join(salida)


def _estilo(parrafo) -> str:
    nodo = parrafo.find(f"{W}pPr/{W}pStyle")
    return (nodo.get(W + "val", "") if nodo is not None else "").lower()


RE_CLAUSULA = re.compile(r"^cl[aá][uú]sula\b", re.IGNORECASE)   # también «CLAÚSULA», mal tildada en muchos Word
RE_NUMERADO = re.compile(r"^(\d+\.\d+|[A-Z]\.)\s")


def _parrafo(parrafo) -> str:
    texto = _texto_de_runs(parrafo).strip()
    if not texto:
        return ""
    limpio = " ".join(texto.replace("**", "").split())
    if RE_CLAUSULA.match(limpio) and len(limpio) < 150:
        return "## " + limpio  # «CLÁUSULA PRIMERA. - ANTECEDENTES», tenga estilo de título o solo negrita
    corto = len(limpio) <= 120 and not RE_NUMERADO.match(limpio)
    estilo = _estilo(parrafo)
    if corto and (estilo in ("title", "titulo", "título", "ttulo") or re.match(r"(heading|ttulo|titulo)1$", estilo)):
        return "\n".join("# " + l.replace("**", "").strip() for l in texto.split("\n") if l.strip())
    if corto and re.match(r"(heading|ttulo|titulo)[2-9]$", estilo):
        return "## " + limpio
    alineacion = parrafo.find(f"{W}pPr/{W}jc")
    centrado = alineacion is not None and alineacion.get(W + "val") == "center"
    if centrado and corto and "\n" not in texto and limpio.upper() == limpio and any(c.isalpha() for c in limpio):
        return "# " + limpio  # línea corta centrada en mayúsculas: título
    return texto


def _celda(celda) -> str:
    texto = " ".join(_texto_de_runs(p).strip() for p in celda.iter(W + "p"))
    return " ".join(texto.replace("|", "/").split())


def _tabla(tabla) -> str:
    filas = []
    for fila in tabla.findall(W + "tr"):
        celdas = [_celda(c) for c in fila.findall(W + "tc")]
        if any(celdas):
            filas.append("| " + " | ".join(celdas) + " |")
    return "\n".join(filas)


def _de_docx(datos: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(datos)) as zip_:
            info = zip_.getinfo("word/document.xml")
            if info.file_size > XML_MAXIMO:
                raise ArchivoIlegible("El Word es demasiado grande para importarlo.")
            raiz = ElementTree.fromstring(zip_.read(info))
    except ArchivoIlegible:
        raise
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as error:
        raise ArchivoIlegible("No se pudo abrir el Word: el archivo está dañado o no es un .docx.") from error
    cuerpo = raiz.find(W + "body")
    if cuerpo is None:
        return ""
    bloques = []
    for nodo in cuerpo:
        if nodo.tag == W + "p":
            bloque = _parrafo(nodo)
        elif nodo.tag == W + "tbl":
            bloque = _tabla(nodo)
        else:
            continue
        if bloque:
            bloques.append(bloque)
    return "\n\n".join(bloques)


# --------------------------------------------------------------------------- PDF y texto
def _de_pdf(datos: bytes) -> str:
    try:
        lector = PdfReader(io.BytesIO(datos))
        paginas = [(p.extract_text() or "") for p in lector.pages[:MAX_PAGINAS_PDF]]
    except Exception as error:  # pypdf lanza varios tipos según el daño del archivo
        raise ArchivoIlegible("No se pudo abrir el PDF: el archivo está dañado o protegido.") from error
    return "\n\n".join(_unir_renglones(p) for p in paginas)


def _unir_renglones(texto: str) -> str:
    """
    En un PDF cada renglón viene cortado donde terminaba la línea impresa. Se unen los renglones de un mismo
    párrafo; un renglón que termina en punto o dos puntos, o una línea en blanco, cierra el párrafo.
    """
    parrafos, actual = [], []
    for linea in texto.split("\n"):
        linea = " ".join(linea.split())
        if not linea:
            if actual:
                parrafos.append(" ".join(actual))
                actual = []
            continue
        actual.append(linea)
        if linea.endswith((".", ":", ";")) or (linea.isupper() and len(linea) < 80):
            parrafos.append(" ".join(actual))
            actual = []
    if actual:
        parrafos.append(" ".join(actual))
    return "\n\n".join(parrafos)


def _de_txt(datos: bytes) -> str:
    for codificacion in ("utf-8-sig", "cp1252"):
        try:
            return datos.decode(codificacion)
        except UnicodeDecodeError:
            continue
    return datos.decode("latin-1")
