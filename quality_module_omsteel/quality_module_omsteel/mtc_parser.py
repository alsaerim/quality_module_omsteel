import re
from collections import defaultdict

import frappe
from frappe import _

# عناصر الكيمياء كما تظهر في رأس جدول الشهادة
ELSET = {"C", "Si", "Mn", "P", "S", "Als", "Alt", "Ni", "Cu", "Mo",
         "V", "Nb", "Ti", "N", "Cr", "Ceq"}

# ربط اسم العنصر في الشهادة باسم الحقل في MTC Coil
FMAP = {
    "C": "c_carbon", "Si": "si_silicon", "Mn": "mn_manganese",
    "P": "p_phosphorus", "S": "s_sulfur", "Als": "als", "Alt": "alt",
    "Ni": "ni_nickel", "Cu": "cu_copper", "Mo": "mo_molybdenum",
    "V": "v_vanadium", "Nb": "nb_niobium", "Ti": "ti_titanium",
    "N": "n_nitrogen", "Cr": "cr_chromium", "Ceq": "ceq",
}

STD_PREFIX = ("ASTM", "EN", "GB", "JIS", "DIN", "BS")
PACK = r"[A-Z0-9]*[A-Z][A-Z0-9]*"

# صف الكيمياء: تسلسل + Pack No + Heat No + الوزن + العدد + (C.C.T + قيم الكيمياء)
CHEM_ROW = re.compile(
    r"^\s*\d+\s+(" + PACK + r")\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d[\d\s]*\d|\d)\s*$"
)


def _std_grade(text):
    """يستخرج الدرجة والمواصفة (يتعامل مع EN و ASTM)."""
    grade = std = None
    gm = re.search(r"Grade\s+(.+?)\s+车号", text) or re.search(r"Grade\s+([^\n]+)", text)
    if gm:
        val = gm.group(1).strip()
        toks = val.split()
        if toks and toks[0] in STD_PREFIX:
            std = " ".join(toks[:2]).strip()
            grade = toks[1] if len(toks) > 1 else val
        else:
            grade = toks[0] if toks else val
    sm = re.search(r"(EN\s?\d{4,}-\d(?:[:：]\s?\d{4})?)", text)
    if sm and not std:
        std = sm.group(1).replace(" ", "")
    return grade, std


def _parse_mech(text):
    """يستخرج الأبعاد والخواص الميكانيكية لكل كويل من الجدول الثاني.
    يُرجع dict: pack_no -> {thickness, width, length, ys, ts, el, bend}."""
    out = {}
    started = False
    for ln in text.splitlines():
        if re.search(r"\bThick\b", ln):
            started = True
            continue
        if not started:
            continue
        toks = ln.split()
        if len(toks) < 8 or not toks[0].isdigit():
            continue
        if not re.fullmatch(PACK, toks[1]) or not re.fullmatch(r"\d+(?:\.\d+)?", toks[2]):
            continue
        pack = toks[1]
        ys = ts = el = bend = None
        for i in range(5, len(toks) - 2):
            if (re.fullmatch(r"\d+", toks[i]) and re.fullmatch(r"\d+", toks[i + 1])
                    and re.fullmatch(r"\d+\.\d+", toks[i + 2])):
                ys, ts, el = toks[i], toks[i + 1], toks[i + 2]
                bend = toks[i + 3] if i + 3 < len(toks) else None
                break
        out[pack] = {
            "thickness": toks[2], "width": toks[3], "length": toks[4],
            "ys": ys, "ts": ts, "el": el, "bend": bend,
        }
    return out


def _parse_chem(text):
    """يستخرج صفوف الكيمياء (يتعامل مع اختلاف عدد العناصر بين الصفحات)."""
    elems, exps = [], []
    for ln in text.splitlines():
        e = [x for x in ln.split() if x in ELSET]
        if len(e) >= 4 and not elems:
            elems = e
        if "T." in ln and re.search(r"10\s*-\d", ln):
            ex = re.findall(r"10\s*(-\d)", ln)
            if len(ex) > len(exps):
                exps = [int(x) for x in ex]
    coils = []
    for ln in text.splitlines():
        m = CHEM_ROW.match(ln.strip())
        if not m:
            continue
        nums = [int(x) for x in m.group(5).split()]
        if len(nums) < 2:
            continue
        chem_vals = nums[1:]
        if not (len(elems) == len(exps) == len(chem_vals)):
            continue
        chem = {FMAP[elems[j]]: round(chem_vals[j] * (10 ** exps[j]), 6)
                for j in range(len(elems))}
        coils.append({
            "pack_no": m.group(1), "heat_no": m.group(2),
            "weight_kg": int(m.group(3)), "chem": chem,
        })
    return coils


def _parse_page(text):
    """يدمج الكيمياء + الميكانيكا + المواصفة/الدرجة/المصنع لكل كويل."""
    grade, spec = _std_grade(text)
    man = re.search(r"Manufacturer[:：]\s*(.+)", text)
    manufacturer = man.group(1).strip() if man else None
    mech = _parse_mech(text)

    coils = []
    for c in _parse_chem(text):
        m = mech.get(c["pack_no"], {})
        width, thick = m.get("width"), m.get("thickness")
        size = "{0} × {1}".format(width, thick) if (width and thick) else None
        c.update({
            "grade": grade,
            "specification": spec,
            "manufacturer": manufacturer,
            "thickness": thick,
            "width": width,
            "length": m.get("length"),
            "size": size,
            "yield_strength": m.get("ys"),
            "tensile_strength": m.get("ts"),
            "elongation": m.get("el"),
            "bend_test": m.get("bend"),
        })
        coils.append(c)
    return coils


# ============================================================
# التنسيق الثاني: شهادة المورد الصيني (رؤوس صينية، أعمدة بالمواقع)
# ============================================================

# ربط اسم العنصر بحقل MTC Coil (نسخة التنسيق الصيني)
FMAP_CN = {
    "C": "c_carbon", "SI": "si_silicon", "MN": "mn_manganese",
    "P": "p_phosphorus", "S": "s_sulfur", "ALS": "als", "AL": "als",
    "ALT": "alt", "CU": "cu_copper", "NI": "ni_nickel", "MO": "mo_molybdenum",
    "V": "v_vanadium", "NB": "nb_niobium", "TI": "ti_titanium",
    "N": "n_nitrogen", "CR": "cr_chromium", "CEQ": "ceq",
}


def _cnf(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _is_cn(text):
    """يكتشف إن كانت الصفحة بتنسيق المورد الصيني."""
    return ("钢卷号" in text) or ("化学成分" in text) or ("证明书编号" in text)


def _parse_page_cn(page):
    """يحلّل صفحة بالتنسيق الصيني اعتماداً على مواقع الأعمدة (extract_words).
    يُرجع نفس شكل قواميس اللفائف المستخدم في التنسيق الإنجليزي."""
    rows = defaultdict(list)
    for w in page.extract_words():
        rows[round(w["top"])].append((w["x0"], w["text"]))
    for t in rows:
        rows[t].sort()
    tops = sorted(rows)

    col = {}
    chem_anchor = []  # (x, element)
    scale_x = []      # (x, exponent)
    for t in tops:
        txt = " ".join(w for _, w in rows[t])
        for x, w in rows[t]:
            if w == "HEAT":
                col["heat"] = x
            elif w == "SAMPLE":
                col["sample"] = x
            elif w == "COIL":
                col["coil"] = x
            elif w == "QTY":
                col["qty"] = x
            elif w == "WEIGHT":
                col["weight"] = x
        if "重量" in txt and any(w == "C" for _, w in rows[t]):
            for x, w in rows[t]:
                if re.fullmatch(r"[A-Za-z]{1,3}", w) and w != "重量":
                    chem_anchor.append((x, w.upper()))
        if "x10" in txt:
            for x, w in rows[t]:
                m = re.match(r"x10(-?\d+)", w)
                if m:
                    scale_x.append((x, int(m.group(1))))
    col.setdefault("weight", 358)
    col.setdefault("qty", 306)

    scale = {}
    for ex, elem in chem_anchor:
        if scale_x:
            scale[elem] = min(scale_x, key=lambda p: abs(p[0] - ex))[1]

    def nearest_col(x):
        return min(col, key=lambda k: abs(col[k] - x))

    data_tops = [t for t in tops
                 if any(re.search(r"[\d.]+\*[\d.]+\*", w) for _, w in rows[t])]

    heat_tokens = [(t, x, w) for t in tops for x, w in rows[t]
                   if col.get("heat") and abs(x - col["heat"]) < 28
                   and re.match(r"^[A-Z0-9]{5,}$", w)]

    def heat_for(dt):
        return min(heat_tokens, key=lambda z: abs(z[0] - dt))[2] if heat_tokens else None

    coils = []
    for dt in data_tops:
        c = {"chem": {}}
        chem_toks = []
        for x, w in rows[dt]:
            if re.search(r"[\d.]+\*[\d.]+\*", w):
                p = w.split("*")
                c["thickness"] = p[0]
                c["width"] = p[1]
                c["size"] = "{0} × {1}".format(p[1], p[0])
                continue
            if x > col["weight"] + 15 and re.match(r"^-?\d+$", w):
                chem_toks.append((x, w))
                continue
            if "." in w and re.match(r"^-?\d+\.\d+$", w) and abs(x - col["weight"]) < 30:
                c["weight_kg"] = _cnf(w)
                continue
            nc = nearest_col(x)
            if nc == "sample":
                c["sample_no"] = w
            elif nc == "coil":
                c["pack_no"] = w
            elif nc == "qty" and re.match(r"^\d+$", w):
                c["qty_pcs"] = int(w)
        c["heat_no"] = heat_for(dt)
        for x, w in chem_toks:
            if not chem_anchor:
                break
            elem = min(chem_anchor, key=lambda p: abs(p[0] - x))[1]
            fn = FMAP_CN.get(elem)
            iv = _cnf(w)
            if fn and iv is not None:
                c["chem"][fn] = round(iv * (10 ** scale.get(elem, 0)), 6)
        if c.get("pack_no") and c.get("weight_kg") is not None:
            coils.append(c)

    # الخواص الميكانيكية — مفتاحها رقم الكويل (钢卷号 COIL NO)
    by_pack = {c["pack_no"]: c for c in coils}
    for t in tops:
        toks = rows[t]
        if toks and toks[0][1] in by_pack:
            nums = [w for _, w in toks[1:]]
            ints = [w for w in nums if re.match(r"^\d+(\.\d+)?$", w)]
            c = by_pack[toks[0][1]]
            if len(ints) >= 4:
                c["yield_strength"] = ints[1]
                c["tensile_strength"] = ints[2]
                c["elongation"] = ints[3]
            if "合格" in nums:
                c["bend_test"] = "Pass/合格"

    # المواصفة والدرجة
    alltxt = "\n".join(" ".join(w for _, w in rows[t]) for t in tops)
    spec = None
    m = re.search(
        r"(ASTM\s+[A-Z]?\d+[A-Za-z0-9/]*\s*-?\s*\d+|EN\s?\d{4,}-\d(?:[:：]\s?\d{4})?|GB[/T\s]*\d+)",
        alltxt,
    )
    if m:
        spec = re.sub(r"\s+", " ", m.group(1)).strip()
    grade = None
    gx = next((x for t in tops for x, w in rows[t] if w == "GRADE"), None)
    ch_top = next((t for t in tops if any(w == "牌号" for _, w in rows[t])), None)
    en_top = next((t for t in tops if any(w == "GRADE" for _, w in rows[t])), None)
    if gx and ch_top and en_top:
        cands = [(x, w) for t in tops if ch_top < t < en_top for x, w in rows[t]
                 if re.fullmatch(r"[A-Z]{0,3}\d{2,4}[A-Z]{0,6}", w)]
        if cands:
            grade = min(cands, key=lambda p: abs(p[0] - gx))[1]
    if not grade and spec:
        tail = re.sub(r"^(ASTM|EN|GB|JIS|DIN|BS)\s*", "", spec).split("/")[0].split()
        grade = tail[0] if tail else None

    for c in coils:
        c.setdefault("grade", grade)
        c.setdefault("specification", spec)
        c.setdefault("manufacturer", None)
        c.setdefault("length", None)
    return coils


@frappe.whitelist()
def extract_coils_from_pdf(docname):
    """يقرأ الـ PDF المرفق ويملأ جدول اللفائف بكل التفاصيل تلقائياً.
    يكتشف التنسيق (إنجليزي / صيني) لكل صفحة ويستخدم المحلّل المناسب."""
    import pdfplumber

    doc = frappe.get_doc("Mill Test Certificate", docname)
    if not doc.mtc_pdf:
        frappe.throw(_("يرجى إرفاق ملف الـ PDF أولاً"))

    file_doc = frappe.get_doc("File", {"file_url": doc.mtc_pdf})
    path = file_doc.get_full_path()

    all_coils = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            if _is_cn(text):
                all_coils.extend(_parse_page_cn(page))
            else:
                all_coils.extend(_parse_page(text))

    if not all_coils:
        frappe.throw(_("تعذّر استخراج أي لفيفة من الملف"))

    doc.set("coils", [])
    total = 0.0
    for c in all_coils:
        row = doc.append("coils", {
            "pack_no": c["pack_no"],
            "heat_no": c["heat_no"],
            "weight_kg": c["weight_kg"],
            "grade": c.get("grade") or doc.grade,
            "item_code": doc.get("default_item"),
            "specification": c.get("specification"),
            "manufacturer": c.get("manufacturer"),
            "thickness": c.get("thickness"),
            "width": c.get("width"),
            "length": c.get("length"),
            "size": c.get("size"),
            "yield_strength": c.get("yield_strength"),
            "tensile_strength": c.get("tensile_strength"),
            "elongation": c.get("elongation"),
            "bend_test": c.get("bend_test"),
        })
        for fieldname, value in c["chem"].items():
            row.set(fieldname, value)
        total += c["weight_kg"]

    doc.total_weight = total
    doc.save()
    return {"coils": len(all_coils), "weight": total}
