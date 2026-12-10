import os
import sys
import re
import glob
import statistics
import json
import subprocess
import shutil
import pandas as pd
import fitz  # PyMuPDF
from google.cloud import vision
from google.oauth2 import service_account
from matching_engine import match_gl_account

CSV_OUTPUT = "Bank_Details.csv"

def get_vision_client():
    creds_json = os.environ.get("GOOGLE_CREDENTIALS_JSON")
    if creds_json:
        # Strip surrounding whitespace or accidental wrapping quotes
        creds_json = creds_json.strip().strip('"\'')
        try:
            info = json.loads(creds_json)
            credentials = service_account.Credentials.from_service_account_info(info)
            print("--> Initialized Google Cloud Vision client using GOOGLE_CREDENTIALS_JSON env var.")
            return vision.ImageAnnotatorClient(credentials=credentials)
        except json.JSONDecodeError as e:
            print(f"ERROR: GOOGLE_CREDENTIALS_JSON is not valid JSON: {e}")
            print(f"  First 200 chars of value: {creds_json[:200]}")
            raise RuntimeError(f"GOOGLE_CREDENTIALS_JSON env var is not valid JSON: {e}")
        except Exception as e:
            print(f"ERROR: Failed to build Vision client from GOOGLE_CREDENTIALS_JSON: {e}")
            raise RuntimeError(f"Failed to initialize Vision client from credentials: {e}")

    # Fallback: local key file (development only)
    env_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if env_path and os.path.exists(env_path):
        print(f"--> Using GOOGLE_APPLICATION_CREDENTIALS file: {env_path}")
        return vision.ImageAnnotatorClient()

    fallback_paths = [
        r"C:\keys\vision-keyvtr.json",
        r"/keys/vision-keyvtr.json",
        r"C:\keys\vision-key.json",
        r"/keys/vision-key.json",
    ]
    for path in fallback_paths:
        if os.path.exists(path):
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = path
            print(f"--> Set GOOGLE_APPLICATION_CREDENTIALS to: {path}")
            return vision.ImageAnnotatorClient()

    raise RuntimeError(
        "No Google credentials found. Set the GOOGLE_CREDENTIALS_JSON environment variable "
        "with the full contents of your service account JSON key."
    )

def sanitize_filename(name):
    if not name:
        return None
    # Remove chars not allowed in Windows/Linux filenames
    name_clean = re.sub(r'[\\/*?:"<>|]', '', name)
    # Replace multiple spaces with a single space
    name_clean = re.sub(r'\s+', ' ', name_clean)
    name_clean = name_clean.strip()
    return name_clean if name_clean else None

def extract_business_name(words):
    # Only keep words in the top half of page 1
    top_words = [w for w in words if w['center_y'] < 500]
    if not top_words:
        return None
        
    # Group words into horizontal lines
    sorted_words = sorted(top_words, key=lambda w: w['center_y'])
    lines = []
    for w in sorted_words:
        placed = False
        for line in lines:
            avg_y = sum(item['center_y'] for item in line) / len(line)
            if abs(w['center_y'] - avg_y) <= 8:
                line.append(w)
                placed = True
                break
        if not placed:
            lines.append([w])
            
    # Split each line into horizontal chunks
    chunks = []
    for line in lines:
        sorted_line = sorted(line, key=lambda w: w['center_x'])
        if not sorted_line:
            continue
            
        current_chunk = [sorted_line[0]]
        for w in sorted_line[1:]:
            gap = w['x_min'] - current_chunk[-1]['x_max']
            if gap > 80:  # Horizontal gap threshold
                chunks.append(current_chunk)
                current_chunk = [w]
            else:
                current_chunk.append(w)
        if current_chunk:
            chunks.append(current_chunk)
            
    # Process chunks to get text, coordinates
    processed_chunks = []
    for chunk in chunks:
        text = ' '.join(w['text'] for w in chunk).strip()
        min_x = min(w['x_min'] for w in chunk)
        max_x = max(w['x_max'] for w in chunk)
        avg_y = sum(w['center_y'] for w in chunk) / len(chunk)
        processed_chunks.append({
            'text': text,
            'min_x': min_x,
            'max_x': max_x,
            'y': avg_y
        })
        
    # Find the zip chunk
    zip_pattern = re.compile(r'\b\d{5}(?:-\d{4})?\b')
    zip_chunks = []
    for chunk in processed_chunks:
        txt = chunk['text']
        txt_lower = txt.lower()
        if 'p.o. box' in txt_lower or 'po box' in txt_lower:
            continue
        # Filter out presort mail barcode tracking lines from being selected as zip chunks
        if '#' in txt or '@' in txt or re.search(r'\b(AV|MB|AI|AUTO|PRESORT|SORT|DIGIT|CR|RT|PRSRT|STD)\b', txt, re.IGNORECASE) or re.search(r'\b0\.\d{3}\b', txt) or re.search(r'\b\d{4,}\s+\d+', txt):
            continue
            
        if zip_pattern.search(txt) and chunk['min_x'] < 600:
            zip_chunks.append(chunk)
            
    if not zip_chunks:
        relaxed_pattern = re.compile(r'\b\d{5}\b')
        for chunk in processed_chunks:
            txt = chunk['text']
            if '#' in txt or '@' in txt or re.search(r'\b(AV|MB|AI|AUTO|PRESORT|SORT|DIGIT|CR|RT|PRSRT|STD)\b', txt, re.IGNORECASE) or re.search(r'\b0\.\d{3}\b', txt) or re.search(r'\b\d{4,}\s+\d+', txt):
                continue
            if relaxed_pattern.search(txt) and chunk['min_x'] < 600:
                zip_chunks.append(chunk)
                
    if not zip_chunks:
        return None
        
    zip_chunk = max(zip_chunks, key=lambda c: c['y'])
    y_zip = zip_chunk['y']
    x_zip = zip_chunk['min_x']
    
    # Find lines above the zip chunk with similar left alignment
    address_candidates = []
    for chunk in processed_chunks:
        if (y_zip - 150 < chunk['y'] < y_zip) and (abs(chunk['min_x'] - x_zip) <= 40):
            txt = chunk['text']
            txt_lower = txt.lower()
            
            # Filter out known bank names or header terms
            if any(term in txt_lower for term in [
                'bank', 'truist', 'america', 'wells fargo', 'statement', 
                'page', 'convenient', 'period', 'cust ref', 'account', 'primary'
            ]):
                continue
            # Filter out pure numbers or short codes (e.g. mail sorting codes)
            if re.match(r'^[\d\s\-C|.]+$', txt) or len(txt) <= 3:
                continue
            # Filter out mail presort barcode / tracking lines (contain #, @, AV, MB, presort codes or digit sequences)
            if '#' in txt or '@' in txt or re.search(r'\b(AV|MB|AI|AUTO|PRESORT|SORT|DIGIT|CR|RT|PRSRT|STD)\b', txt, re.IGNORECASE) or re.search(r'\b0\.\d{3}\b', txt) or re.search(r'\b\d{4,}\s+\d+', txt):
                continue
            if not re.search(r'[a-zA-Z]{2,}', txt):
                continue
                
            address_candidates.append(chunk)
            
    if not address_candidates:
        return None
        
    # Sort candidates by y (top to bottom)
    address_candidates = sorted(address_candidates, key=lambda c: c['y'])
    
    # The first candidate is the business name!
    return address_candidates[0]['text']

def convert_document_to_pdf(input_path, output_dir):
    """
    Converts non-PDF document formats (.pages, .docx, .doc, .odt, .rtf) to PDF using LibreOffice.
    Returns the path to the converted PDF file.
    """
    ext = os.path.splitext(input_path)[1].lower()
    if ext == ".pdf":
        return input_path

    os.makedirs(output_dir, exist_ok=True)
    
    # Try finding soffice binary across platforms
    soffice_bin = os.environ.get("SOFFICE_PATH")
    if not soffice_bin:
        if sys.platform == "win32":
            win_paths = [
                r"C:\Program Files\LibreOffice\program\soffice.exe",
                r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"
            ]
            soffice_bin = next((p for p in win_paths if os.path.exists(p)), "soffice")
        else:
            soffice_bin = "soffice"

    cmd = [
        soffice_bin,
        "--headless",
        "--convert-to", "pdf",
        "--outdir", output_dir,
        input_path
    ]
    
    print(f"--> Converting {input_path} ({ext}) to PDF via LibreOffice...")
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
        if res.returncode != 0:
            print(f"Warning: LibreOffice conversion exit code {res.returncode}: {res.stderr}")
    except Exception as e:
        print(f"ERROR executing LibreOffice conversion: {e}")
        raise

    base_name = os.path.splitext(os.path.basename(input_path))[0]
    expected_pdf = os.path.join(output_dir, f"{base_name}.pdf")
    if os.path.exists(expected_pdf):
        return expected_pdf

    # Fallback search for any newly created pdf in output_dir
    candidates = glob.glob(os.path.join(output_dir, "*.pdf"))
    if candidates:
        return candidates[0]

    raise FileNotFoundError(f"LibreOffice failed to generate PDF output for {input_path}")

def convert_pdf_to_png(pdf_path, temp_dir):
    ext = os.path.splitext(pdf_path)[1].lower()
    if ext in ['.pages', '.docx', '.doc', '.odt', '.rtf']:
        pdf_path = convert_document_to_pdf(pdf_path, temp_dir)

    print(f"Segmenting PDF: {pdf_path}...")
    os.makedirs(temp_dir, exist_ok=True)
    
    doc = fitz.open(pdf_path)
    print(f"Total pages detected: {len(doc)}")
    
    png_paths = []
    for i, page in enumerate(doc):
        zoom = 150 / 72  # 72 is default PDF DPI
        mat = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat)
        
        output_path = os.path.join(temp_dir, f"page_{i+1}.png")
        pix.save(output_path)
        print(f"  Page {i+1} saved temporarily to: {output_path}")
        png_paths.append(output_path)
        
    return png_paths

def ocr_page_to_words(client, png_path):
    print(f"Running OCR on {png_path}...")
    with open(png_path, "rb") as image_file:
        content = image_file.read()
        
    image = vision.Image(content=content)
    response = client.document_text_detection(image=image)
    
    words_data = []
    
    if not response.full_text_annotation:
        print(f"  Warning: No text detected in {png_path}")
        return words_data
        
    for page in response.full_text_annotation.pages:
        for block in page.blocks:
            for paragraph in block.paragraphs:
                for word in paragraph.words:
                    word_text = "".join([symbol.text for symbol in word.symbols])
                    
                    vertices = word.bounding_box.vertices
                    xs = [v.x for v in vertices if v.x is not None]
                    ys = [v.y for v in vertices if v.y is not None]
                    
                    if not xs or not ys:
                        continue
                        
                    x_min, x_max = min(xs), max(xs)
                    y_min, y_max = min(ys), max(ys)
                    
                    words_data.append({
                        "text": word_text,
                        "x_min": x_min,
                        "x_max": x_max,
                        "y_min": y_min,
                        "y_max": y_max,
                        "center_x": (x_min + x_max) / 2,
                        "center_y": (y_min + y_max) / 2
                    })
                    
    return words_data

def estimate_skew(words):
    # Agrupar groseramente en líneas con y_tol=25
    sorted_words = sorted(words, key=lambda w: w['center_y'])
    lines = []
    for w in sorted_words:
        placed = False
        for line in lines:
            avg_y = sum(item['center_y'] for item in line) / len(line)
            if abs(w['center_y'] - avg_y) <= 25:
                line.append(w)
                placed = True
                break
        if not placed:
            lines.append([w])
            
    slopes = []
    for line in lines:
        if len(line) >= 4:
            sorted_line = sorted(line, key=lambda w: w['center_x'])
            w_first = sorted_line[0]
            w_last = sorted_line[-1]
            dx = w_last['center_x'] - w_first['center_x']
            dy = w_last['center_y'] - w_first['center_y']
            if dx > 300:
                slopes.append(dy / dx)
    return statistics.median(slopes) if slopes else 0.0

def group_words_into_lines(words, y_tol=8):
    sorted_words = sorted(words, key=lambda w: w['center_y'])
    lines = []
    for w in sorted_words:
        placed = False
        for line in lines:
            avg_y = sum(item['center_y'] for item in line) / len(line)
            if abs(w['center_y'] - avg_y) <= y_tol:
                line.append(w)
                placed = True
                break
        if not placed:
            lines.append([w])
            
    sorted_lines = []
    for line in lines:
        sorted_line = sorted(line, key=lambda w: w['center_x'])
        avg_y = sum(w['center_y'] for w in sorted_line) / len(sorted_line)
        text = ' '.join(w['text'] for w in sorted_line)
        sorted_lines.append((avg_y, text))
    return sorted(sorted_lines, key=lambda x: x[0])

def parse_amount(line):
    # Try to find common OCR misreadings of trailing '1'
    line_clean = re.sub(r'(\d+[\.,]\d)\s*[\*l\|/iI\\]', r'\g<1>1', line)
    
    # 1. Try to find standard two-decimal amount:
    matches = re.findall(r'\b\d{1,3}(?:,\d{3})*\.\d{2}\b', line_clean)
    if matches:
        return float(matches[-1].replace(',', ''))
        
    # 2. Try to find a decimal number with 1 decimal digit:
    matches_1dec = re.findall(r'\b\d{1,3}(?:,\d{3})*\.\d{1}\b', line_clean)
    if matches_1dec:
        return float(matches_1dec[-1].replace(',', ''))
        
    # 3. Try to find any decimal:
    matches_any_dec = re.findall(r'\d+(?:,\d{3})*\.\d+', line_clean)
    if matches_any_dec:
        return float(matches_any_dec[-1].replace(',', ''))
        
    return None

def clean_check_line(line):
    cleaned = re.sub(r'[^\w\s/\.\,\-]', '', line)
    match = re.search(r'(\d{2}/\d{2})\s+(\d+)\-?\s+(\d+(?:,\d{3})*\.\d{2})', cleaned)
    if match:
        return {
            'date': match.group(1),
            'check_number': match.group(2),
            'amount': float(match.group(3).replace(',', ''))
        }
    return None

def parse_standard_section(lines):
    transactions = []
    current_tx = None
    
    for y, text in lines:
        # Robust transaction pattern matching 1 or 2 decimal digits
        match = re.match(r'^(\d{2}/\d{2})\s+(\d{1,3}(?:,\d{3})*\.\d{1,2})\s+(.*)$', text)
        if match:
            date = match.group(1)
            amount = float(match.group(2).replace(',', ''))
            rest = match.group(3).strip()
            
            current_tx = {
                'date': date,
                'amount': amount,
                'description': rest
            }
            transactions.append(current_tx)
        else:
            # If it's not a transaction line, check if it is a header line to ignore
            if any(h in text for h in ['Date posted', 'Date', 'posted', 'Amount', 'description', 'Reference', 'number', 'Transactions', 'continued']):
                if not any(k in text for k in ['PNC Merchant Deposit', 'ATM Deposit', 'POS Purchase', 'Zelle From', 'Zelle To']):
                    continue
                    
            if current_tx and not any(k in text for k in ['Total', 'Subtotal', 'balance']):
                current_tx['description'] += " " + text.strip()
                
    return transactions

def save_dataframe_to_csv(df, filepath):
    if not filepath:
        return
    dir_path = os.path.dirname(filepath)
    if dir_path:
        os.makedirs(dir_path, exist_ok=True)
        
    df_copy = df.copy()
    if 'description' in df_copy.columns:
        df_copy['description'] = df_copy['description'].apply(lambda x: str(x)[:98] if pd.notnull(x) else x)
        
    df_copy.to_csv(filepath, index=False, encoding='utf-8')
    print(f"--> Consolidated transactions successfully exported to '{filepath}' ({len(df)} records)")

def format_df_to_standard_columns(df):
    formatted_rows = []
    if not df.empty:
        for _, row in df.iterrows():
            cat = str(row.get('category', '')).strip()
            amt = row.get('amount', 0.0)
            
            chk = ''
            desc = str(row.get('description', '')).strip()
            
            if desc.startswith('Check '):
                m = re.match(r'^Check\s+(\d+)\s*(.*)$', desc)
                if m:
                    chk = m.group(1)
                    desc = m.group(2).strip()
                    if not desc:
                        desc = "Check"
                        
            is_deposit = False
            if cat in [
                "Deposits/Credits", "ATM Deposits and Additions", "Other Additions", "Deposits", 
                "Deposits and other credits", "Electronic Deposits", "Deposits, credits and interest"
            ]:
                is_deposit = True
                
            dep_val = amt if is_deposit else None
            wit_val = amt if not is_deposit else None
            
            formatted_rows.append({
                'date': row['date'],
                'checknumber': chk,
                'description': desc,
                'Deposits': dep_val,
                'Withdrawals': wit_val
            })
        
    res_df = pd.DataFrame(formatted_rows, columns=['date', 'checknumber', 'description', 'Deposits', 'Withdrawals'])
    return res_df

def detect_bank(p1_words):
    all_text = ' '.join(w['text'].lower() for w in p1_words)
    if 'wells fargo' in all_text or ('wells' in all_text and 'fargo' in all_text):
        return 'WELLS_FARGO'
    elif 'bank of america' in all_text or 'bankofamerica' in all_text:
        return 'BANK_OF_AMERICA'
    elif 'td bank' in all_text or 'td business' in all_text or 'tdbank' in all_text:
        return 'TD_BANK'
    elif 'truist' in all_text:
        return 'TRUIST'
    elif 'pnc' in all_text:
        return 'PNC'
    return None

def clean_amount(val_str):
    if not val_str:
        return None
    val_str = str(val_str).strip()
    cleaned = re.sub(r'[^\d.,\-]', '', val_str)
    if not cleaned:
        return None
    match = re.search(r'[.,](\d{1,2})$', cleaned)
    if match:
        decimal_part = match.group(1)
        integer_part = cleaned[:-(len(decimal_part) + 1)]
        integer_digits = re.sub(r'[^\d\-]', '', integer_part)
        cleaned = integer_digits + '.' + decimal_part
    else:
        cleaned = re.sub(r'[^\d\-]', '', cleaned)
    try:
        return float(cleaned)
    except:
        return None

def estimate_skew_wf(words):
    slopes = []
    sorted_words = sorted(words, key=lambda w: w['center_x'])
    for i in range(len(sorted_words)):
        w1 = sorted_words[i]
        for j in range(i + 1, min(i + 15, len(sorted_words))):
            w2 = sorted_words[j]
            dx = w2['center_x'] - w1['center_x']
            dy = w2['center_y'] - w1['center_y']
            if 15 < dx < 120 and abs(dy) < 12:
                slopes.append(dy / dx)
    return statistics.median(slopes) if slopes else 0.0

def extract_wells_fargo_statement_date(p1_words=None, pdf_path=None):
    """
    Extracts statement ending date (month, 4-digit year) from Page 1 of a Wells Fargo statement.
    Checks under header titles like 'Initiate Business Checking SM', 'Business Checking SM',
    'Page 1 of', etc.
    Returns (statement_month, statement_year) e.g. (7, 2025).
    """
    MONTH_MAP = {
        'jan': 1, 'january': 1, 'feb': 2, 'february': 2, 'mar': 3, 'march': 3,
        'apr': 4, 'april': 4, 'may': 5, 'jun': 6, 'june': 6,
        'jul': 7, 'july': 7, 'aug': 8, 'august': 8, 'sep': 9, 'september': 9,
        'oct': 10, 'october': 10, 'nov': 11, 'november': 11, 'dec': 12, 'december': 12
    }
    
    text_candidates = []
    
    if pdf_path:
        try:
            import fitz
            doc = fitz.open(pdf_path)
            if len(doc) > 0:
                text_candidates.append(doc[0].get_text('text'))
            doc.close()
        except Exception:
            pass
            
    if p1_words:
        words_sorted = sorted(p1_words, key=lambda w: (w.get('center_y', 0), w.get('center_x', 0)))
        text_candidates.append(' '.join(w.get('text', '') for w in words_sorted))
        
    months_pattern = r'(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
    date_regex_1 = re.compile(months_pattern + r'\s+(\d{1,2})\s*,?\s*(20\d{2}|\d{2})', re.IGNORECASE)
    date_regex_2 = re.compile(r'\b(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})\b')
    
    for text in text_candidates:
        m1 = date_regex_1.search(text)
        if m1:
            m_name = m1.group(1).lower()[:3]
            m_num = MONTH_MAP.get(m_name, 1)
            y_str = m1.group(3)
            y_num = int(y_str) if len(y_str) == 4 else 2000 + int(y_str)
            return m_num, y_num
            
        m2 = date_regex_2.search(text)
        if m2:
            m_num = int(m2.group(1))
            y_str = m2.group(3)
            y_num = int(y_str) if len(y_str) == 4 else 2000 + int(y_str)
            return m_num, y_num
            
    return 1, 2026

def run_wells_fargo_pipeline(all_pages_words, pdf_path, csv_output=None):
    print("=== STARTING WELLS FARGO DETECTION AND PARSING ===")
    
    p1_words = all_pages_words.get('page_1', [])
    stmt_month, stmt_year = extract_wells_fargo_statement_date(p1_words, pdf_path)
    print(f"--> EXTRACTED WELLS FARGO STATEMENT DATE: Month={stmt_month}, Year={stmt_year}")
    
    page_skews = {}
    non_zero_skews = []
    for page_key, words in all_pages_words.items():
        if words:
            skew = estimate_skew_wf(words)
            page_skews[page_key] = skew
            if abs(skew) > 0.0001:
                non_zero_skews.append(skew)
                
    median_skew = statistics.median(non_zero_skews) if non_zero_skews else 0.0
    
    robust_skews = {}
    for page_key, skew in page_skews.items():
        if abs(skew) <= 0.0001:
            robust_skews[page_key] = median_skew
        else:
            robust_skews[page_key] = skew
            
    summary_page = 1
    summary_totals = {}
    period = None
    warnings = []
    
    for page_key in ['page_1', 'page_2']:
        p_words = all_pages_words.get(page_key, [])
        if not p_words:
            continue
            
        p_skew = robust_skews[page_key]
        p_corr = []
        for w in p_words:
            w_c = w.copy()
            w_c['center_y'] = w['center_y'] - w['center_x'] * p_skew
            p_corr.append(w_c)
            
        p_lines = []
        for w in sorted(p_corr, key=lambda w: w['center_y']):
            placed = False
            for line in p_lines:
                avg_y = sum(item['center_y'] for item in line) / len(line)
                if abs(w['center_y'] - avg_y) <= 6:
                    line.append(w)
                    placed = True
                    break
            if not placed:
                p_lines.append([w])
                
        temp_summary = {}
        for line in sorted(p_lines, key=lambda l: sum(w['center_y'] for w in l)/len(l)):
            sorted_line = sorted(line, key=lambda w: w['center_x'])
            line_text = ' '.join(w['text'] for w in sorted_line)
            
            avg_y = sum(w['center_y'] for w in line) / len(line)
            if avg_y >= 600:
                continue
                
            matches = re.findall(r'\b\d{1,3}(?:[.,]\d{3})*[.,]\d{2}\b', line_text)
            if not matches:
                continue
            amount = clean_amount(matches[-1])
            
            lower_txt = line_text.lower()
            if 'beginning balance' in lower_txt:
                temp_summary['Beginning Balance'] = amount
            elif 'deposits' in lower_txt and 'credits' in lower_txt:
                temp_summary['Deposits/Credits'] = amount
            elif 'withdrawals' in lower_txt and 'debits' in lower_txt:
                temp_summary['Withdrawals/Debits'] = amount
            elif 'ending balance' in lower_txt:
                temp_summary['Ending Balance'] = amount
                
        if 'Beginning Balance' in temp_summary or 'Ending Balance' in temp_summary:
            summary_totals = temp_summary
            summary_page = int(page_key.split('_')[1])
            
            # Find period from the summary page lines
            for line in sorted(p_lines, key=lambda l: sum(w['center_y'] for w in l)/len(l)):
                sorted_line = sorted(line, key=lambda w: w['center_x'])
                line_text = ' '.join(w['text'] for w in sorted_line)
                if 'ending balance' in line_text.lower():
                    wf_match = re.search(r'(ending\s+balance\s+on\s+[^$]+)', line_text, re.IGNORECASE)
                    if wf_match:
                        period = wf_match.group(1).strip()
                    else:
                        period = "Ending Balance"
            break
            
    print(f"\n=== WELLS FARGO REPORT SUMMARY (PAGE {summary_page}) ===")
    for cat, val in summary_totals.items():
        print(f"  {cat}: ${val:,.2f}")
    print()
    
    all_transactions = []
    current_date = None
    parsing_ended = False
    
    page_keys = sorted(all_pages_words.keys(), key=lambda k: int(k.split('_')[1]))
    
    for page_key in page_keys:
        page_num = int(page_key.split('_')[1])
        if page_num < summary_page:
            continue
            
        words = all_pages_words[page_key]
        if not words or parsing_ended:
            continue
            
        skew = robust_skews[page_key]
        corr_words = []
        for w in words:
            w_c = w.copy()
            w_c['y_raw'] = w['center_y']
            w_c['center_y'] = w['center_y'] - w['center_x'] * skew
            corr_words.append(w_c)
            
        # Group all words on the page first to detect table/heading boundaries
        all_lines = []
        for w in sorted(corr_words, key=lambda w: w['center_y']):
            placed = False
            for line in all_lines:
                avg_y = sum(item['center_y'] for item in line) / len(line)
                if abs(w['center_y'] - avg_y) <= 9:
                    line.append(w)
                    placed = True
                    break
            if not placed:
                all_lines.append([w])

        y_start = None
        for line in all_lines:
            full_line_str = ' '.join(w['text'] for w in sorted(line, key=lambda w: w['center_x'])).strip()
            if 'transaction history' in full_line_str.lower():
                y_start = sum(w['center_y'] for w in line) / len(line) - 5
                break

        if y_start is None:
            if page_num == summary_page:
                y_start = 700
            else:
                y_start = 265
            
        table_words = [w for w in corr_words if w['center_y'] > y_start]
        
        lines = []
        for w in sorted(table_words, key=lambda w: w['center_y']):
            placed = False
            for line in lines:
                avg_y = sum(item['center_y'] for item in line) / len(line)
                if abs(w['center_y'] - avg_y) <= 9:
                    line.append(w)
                    placed = True
                    break
            if not placed:
                lines.append([w])
                
        active_tx = None
        for line in sorted(lines, key=lambda l: sum(w['center_y'] for w in l)/len(l)):
            full_line_str = ' '.join(w['text'] for w in sorted(line, key=lambda w: w['center_x'])).strip()
            
            if any(term in full_line_str.lower() for term in ['summary of checks', 'checks listed are also', 'service fee summary', 'totals', 'total']):
                parsing_ended = True
                break
                
            date_words = [w for w in line if w['center_x'] < 200]
            chk_words = [w for w in line if 200 <= w['center_x'] < 300]
            desc_words = [w for w in line if 300 <= w['center_x'] < 800]
            dep_words = [w for w in line if 800 <= w['center_x'] < 950]
            wit_words = [w for w in line if 950 <= w['center_x'] < 1080]
            
            date_str = ' '.join(w['text'] for w in sorted(date_words, key=lambda w: w['center_x'])).strip()
            chk_str = ' '.join(w['text'] for w in sorted(chk_words, key=lambda w: w['center_x'])).strip()
            desc_str = ' '.join(w['text'] for w in sorted(desc_words, key=lambda w: w['center_x'])).strip()
            dep_str = ' '.join(w['text'] for w in sorted(dep_words, key=lambda w: w['center_x'])).strip()
            wit_str = ' '.join(w['text'] for w in sorted(wit_words, key=lambda w: w['center_x'])).strip()
            
            if any(h in desc_str.lower() for h in ['description', 'continued', 'totals', 'ending daily']):
                continue
                
            check_num = chk_str if (chk_str.isdigit() and len(chk_str) >= 3) else None
            dep_amt = clean_amount(dep_str)
            wit_amt = clean_amount(wit_str)
            
            is_new_tx = (dep_amt is not None) or (wit_amt is not None) or (check_num is not None)
            
            if is_new_tx:
                if active_tx:
                    all_transactions.append(active_tx)
                    active_tx = None
                    
                if date_str:
                    if re.match(r'^\d{1,2}/\d{1,2}$', date_str):
                        current_date = date_str
                    elif date_str in ['5', '555', '5555555']:
                        pass
                    elif '/' in date_str:
                        m = re.search(r'(\d{1,2}/\d{1,2})', date_str)
                        if m:
                            current_date = m.group(1)
                            
                if not current_date:
                    current_date = '1/2'
                    
                category = ""
                amount = 0.0
                if dep_amt is not None:
                    category = "Deposits/Credits"
                    amount = dep_amt
                elif wit_amt is not None:
                    category = "Withdrawals/Debits"
                    amount = wit_amt
                    
                m_part, d_part = current_date.split('/')
                m_int = int(m_part)
                d_int = int(d_part)
                
                if stmt_month and m_int > stmt_month:
                    tx_year = stmt_year - 1
                else:
                    tx_year = stmt_year
                    
                formatted_date = f"{m_int:02d}/{d_int:02d}/{tx_year}"
                
                final_desc = desc_str
                if check_num:
                    final_desc = f"Check {check_num} {desc_str}".strip()
                    
                active_tx = {
                    'date': formatted_date,
                    'amount': amount,
                    'description': final_desc,
                    'category': category
                }
            else:
                if active_tx and desc_str:
                    active_tx['description'] += " " + desc_str
                    
        if active_tx:
            all_transactions.append(active_tx)
            active_tx = None
            
        if parsing_ended:
            break
            
    for t in all_transactions:
        t['description'] = re.sub(r'\s+', ' ', t['description']).strip()
        
    df = pd.DataFrame(all_transactions)
    df = df[['date', 'amount', 'description', 'category']]
    formatted_df = format_df_to_standard_columns(df)
    save_dataframe_to_csv(formatted_df, csv_output)
    
    if len(df) > 0:
        df_sums = df.groupby('category')['amount'].sum().to_dict()
        df_counts = df.groupby('category').size().to_dict()
    else:
        df_sums = {}
        df_counts = {}
    
    reconciliation = []
    summary_dep = summary_totals.get('Deposits/Credits', 0.0)
    if summary_dep is None:
        summary_dep = 0.0
    detail_dep = df_sums.get('Deposits/Credits', 0.0)
    if summary_dep == 0.0 and detail_dep != 0.0:
        print(f"Self-correcting Wells Fargo category 'Deposits/Credits': Summary was 0.0/None but Detail Sum was {detail_dep}")
        summary_dep = detail_dep
        warnings.append(f"Verify the summary in bank statement. Best solution is to give a second pass the image again and tell to Google Vision to look for the Summary Box and try to extract the data, if still miss then apply the discrepancy patching with the Alert Message. Overwrote 'Deposits/Credits' summary with detail sum of ${detail_dep:,.2f}.")
    reconciliation.append({
        'Category': 'Deposits/Credits',
        'Summary Amount': summary_dep,
        'Detail Sum': detail_dep,
        'Difference': round(detail_dep - summary_dep, 2),
        'Items Count': df_counts.get('Deposits/Credits', 0)
    })
    
    summary_wit = summary_totals.get('Withdrawals/Debits', 0.0)
    if summary_wit is None:
        summary_wit = 0.0
    detail_wit = df_sums.get('Withdrawals/Debits', 0.0)
    if summary_wit == 0.0 and detail_wit != 0.0:
        print(f"Self-correcting Wells Fargo category 'Withdrawals/Debits': Summary was 0.0/None but Detail Sum was {detail_wit}")
        summary_wit = detail_wit
        warnings.append(f"Verify the summary in bank statement. Best solution is to give a second pass the image again and tell to Google Vision to look for the Summary Box and try to extract the data, if still miss then apply the discrepancy patching with the Alert Message. Overwrote 'Withdrawals/Debits' summary with detail sum of ${detail_wit:,.2f}.")
    reconciliation.append({
        'Category': 'Withdrawals/Debits',
        'Summary Amount': summary_wit,
        'Detail Sum': detail_wit,
        'Difference': round(detail_wit - summary_wit, 2),
        'Items Count': df_counts.get('Withdrawals/Debits', 0)
    })
    
    reconciliation_df = pd.DataFrame(reconciliation)
    print("\n=== MATHEMATICAL RECONCILIATION WITH PANDAS (WELLS FARGO) ===")
    print(reconciliation_df.to_string(index=False, formatters={
        'Summary Amount': lambda x: f"${x:,.2f}",
        'Detail Sum': lambda x: f"${x:,.2f}",
        'Difference': lambda x: f"${x:,.2f}"
    }))
    print()
    
    total_diff = reconciliation_df['Difference'].abs().sum()
    if total_diff == 0.0:
        print(f"SUCCESSFUL RECONCILIATION: The sum of details matches the Page {summary_page} summary PERFECTLY.")
    else:
        print(f"WARNING: Total difference of ${total_diff:.2f}.")
        
    return formatted_df, reconciliation, summary_page, period, warnings

def extract_pnc_statement_date(p1_words=None, pdf_path=None):
    """
    Extracts statement period dates (start_month, start_year, end_month, end_year)
    from Page 1 of a PNC Bank statement.
    Checks near/below header titles like 'Business Checking Plus', 'Business Checking', 'PNC Bank', etc.
    Returns (start_month, start_year, end_month, end_year).
    """
    text_candidates = []
    
    if pdf_path:
        try:
            import fitz
            doc = fitz.open(pdf_path)
            if len(doc) > 0:
                text_candidates.append(doc[0].get_text('text'))
            doc.close()
        except Exception:
            pass
            
    if p1_words:
        words_sorted = sorted(p1_words, key=lambda w: (w.get('center_y', 0), w.get('center_x', 0)))
        text_candidates.append(' '.join(w.get('text', '') for w in words_sorted))
        
    for text in text_candidates:
        m = re.search(r'For\s+the\s+Per[iodl1]{2,4}\s+(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})\s+(?:to|through|-)\s+(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})', text, re.IGNORECASE)
        if m:
            sm = int(m.group(1))
            sy_str = m.group(3)
            sy = int(sy_str) if len(sy_str) == 4 else 2000 + int(sy_str)
            em = int(m.group(4))
            ey_str = m.group(6)
            ey = int(ey_str) if len(ey_str) == 4 else 2000 + int(ey_str)
            return sm, sy, em, ey
            
        m_single = re.search(r'\b(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})\b', text)
        if m_single:
            m_num = int(m_single.group(1))
            y_str = m_single.group(3)
            y_num = int(y_str) if len(y_str) == 4 else 2000 + int(y_str)
            return m_num, y_num, m_num, y_num
            
    return 1, 2026, 1, 2026

def run_pnc_pipeline(all_pages_words, pdf_path, csv_output=None):
    print("=== STARTING PNC BANK PROCESSING ===")
    
    p1_words = all_pages_words.get('page_1', [])
    start_month, start_year, end_month, end_year = extract_pnc_statement_date(p1_words, pdf_path)
    print(f"--> EXTRACTED PNC STATEMENT PERIOD: {start_month}/{start_year} to {end_month}/{end_year}")
    
    if not p1_words:
        print("Error: Could not extract data from Page 1.")
        return
        
    left_p1 = [w for w in p1_words if w['center_x'] < 620]
    right_p1 = [w for w in p1_words if w['center_x'] >= 620]
    
    left_p1_lines = group_words_into_lines(left_p1, y_tol=8)
    right_p1_lines = group_words_into_lines(right_p1, y_tol=8)
    
    summary_totals = {}
    period = None
    warnings = []
    all_p1_lines = group_words_into_lines(p1_words, y_tol=8)
    for y, line in all_p1_lines:
        pnc_match = re.search(r'\bFor\s+the\s+Per[iodl1]{2,4}\s+(.*?)(?:\bPrimary\b|\bAccount\b|$)', line, re.IGNORECASE)
        if pnc_match:
            period = f"For the Period {pnc_match.group(1).strip()}"
            break
    
    for y, line in left_p1_lines:
        if 'ATM Deposits' in line:
            summary_totals['ATM Deposits and Additions'] = parse_amount(line)
        elif 'Other Additions' in line and 'Deposits' not in line:
            summary_totals['Other Additions'] = parse_amount(line)
        elif line.strip().startswith('Deposits ') or line.strip() == 'Deposits' or 'Deposits' in line:
            amt = parse_amount(line)
            if amt is not None and 'ATM Deposits' not in line and 'Other' not in line:
                summary_totals['Deposits'] = amt
            
    for y, line in right_p1_lines:
        if line.startswith('Checks ') or line == 'Checks':
            amt = parse_amount(line)
            if amt is not None:
                summary_totals['Checks'] = amt
        elif 'Debit Card Purchases' in line:
            summary_totals['Debit Card Purchases'] = parse_amount(line)
        elif 'POS Purchases' in line:
            summary_totals['POS Purchases'] = parse_amount(line)
        elif 'ATM / Misc' in line or 'ATM/Misc' in line:
            summary_totals['ATM/Misc. Debit Card Transactions'] = parse_amount(line)
        elif 'ACH Deductions' in line:
            summary_totals['ACH Deductions'] = parse_amount(line)
        elif 'Service Charges' in line:
            summary_totals['Service Charges and Fees'] = parse_amount(line)
        elif 'Other Deductions' in line:
            summary_totals['Other Deductions'] = parse_amount(line)
            
    print("\n=== REPORT SUMMARY (PAGE 1) ===")
    for cat, val in summary_totals.items():
        if val is not None:
            print(f"  {cat}: ${val:,.2f}")
        else:
            print(f"  {cat}: None")
    print()

    details = []
    
    page_keys = sorted(all_pages_words.keys(), key=lambda k: int(k.split('_')[1]))
    for page_key in page_keys:
        page_num = int(page_key.split('_')[1])
        if page_num == 1:
            continue
            
        words = all_pages_words[page_key]
        if not words:
            continue
            
        skew = estimate_skew(words)
        corr_words = []
        for w in words:
            w_c = w.copy()
            w_c['center_y'] = w['center_y'] - w['center_x'] * skew
            corr_words.append(w_c)
            
        lines = group_words_into_lines(corr_words, y_tol=8)
        
        headers = []
        for y, text in lines:
            txt_lower = text.lower()
            if 'atm deposits and additions' in txt_lower or 'atm deposits' in txt_lower:
                headers.append((y, 'ATM Deposits and Additions'))
            elif 'other additions' in txt_lower:
                headers.append((y, 'Other Additions'))
            elif text.strip() == 'Deposits' or (text.strip().startswith('Deposits') and len(text.strip()) < 15):
                headers.append((y, 'Deposits'))
            elif 'checks and substitute' in txt_lower:
                headers.append((y, 'Checks'))
            elif 'debit card purchases' in txt_lower:
                headers.append((y, 'Debit Card Purchases'))
            elif 'pos purchases' in txt_lower:
                headers.append((y, 'POS Purchases'))
            elif 'atm / misc' in txt_lower or 'atm/misc' in txt_lower:
                headers.append((y, 'ATM/Misc. Debit Card Transactions'))
            elif 'ach deductions' in txt_lower:
                headers.append((y, 'ACH Deductions'))
            elif 'service charges and fees' in txt_lower or 'service charges' in txt_lower:
                headers.append((y, 'Service Charges and Fees'))
            elif 'other deductions' in txt_lower:
                headers.append((y, 'Other Deductions'))
            elif any(k in txt_lower for k in ['detail of services used', 'daily balance', 'relationship pricing', 'maintenance fee']):
                headers.append((y, 'END'))
                
        headers = sorted(headers, key=lambda h: h[0])
        
        segments = []
        for i in range(len(headers)):
            y_start, cat = headers[i]
            if cat == 'END':
                break
            y_end = 9999.0
            if i + 1 < len(headers):
                y_end = headers[i+1][0]
            segments.append((y_start, y_end, cat))
            
        for y_start, y_end, cat in segments:
            if cat == 'Checks':
                checks_words = [w for w in corr_words if y_start + 25 <= w['center_y'] < y_end]
                col1_w = [w for w in checks_words if w['center_x'] < 450]
                col2_w = [w for w in checks_words if 450 <= w['center_x'] < 790]
                col3_w = [w for w in checks_words if w['center_x'] >= 790]
                
                for col_w in [col1_w, col2_w, col3_w]:
                    col_lines = group_words_into_lines(col_w, y_tol=8)
                    for y, line in col_lines:
                        chk = clean_check_line(line)
                        if chk:
                            details.append({
                                'date': chk['date'],
                                'amount': chk['amount'],
                                'description': f"Check {chk['check_number']}",
                                'category': 'Checks'
                            })
            else:
                seg_words = [w for w in corr_words if y_start <= w['center_y'] < y_end]
                seg_lines = group_words_into_lines(seg_words, y_tol=8)
                seg_txs = parse_standard_section(seg_lines)
                for t in seg_txs:
                    t['category'] = cat
                    details.append(t)
                    
    for t in details:
        date_str = t['date'].replace('-', '')
        match = re.search(r'(\d{1,2})/(\d{1,2})', date_str)
        if match:
            m_int = int(match.group(1))
            d_int = int(match.group(2))
            
            if start_month and end_month and start_year and end_year:
                if start_month > end_month:
                    if m_int >= start_month:
                        tx_year = start_year
                    else:
                        tx_year = end_year
                else:
                    if m_int > end_month:
                        tx_year = end_year - 1
                    else:
                        tx_year = end_year
            else:
                tx_year = 2026
                
            t['date'] = f"{m_int:02d}/{d_int:02d}/{tx_year}"
        else:
            t['date'] = f"01/01/{end_year if end_year else 2026}"
            
        t['description'] = re.sub(r'\s+', ' ', t['description']).strip()
        
    df = pd.DataFrame(details)
    formatted_df = format_df_to_standard_columns(df)
    save_dataframe_to_csv(formatted_df, csv_output)
    
    if len(df) > 0:
        df_sums = df.groupby('category')['amount'].sum().to_dict()
        df_counts = df.groupby('category').size().to_dict()
    else:
        df_sums = {}
        df_counts = {}
    
    reconciliation = []
    all_categories = set(summary_totals.keys()) | set(df_sums.keys())
    for category in all_categories:
        sum_val = summary_totals.get(category, 0.0)
        if sum_val is None:
            sum_val = 0.0
        det_sum = df_sums.get(category, 0.0)
        det_count = df_counts.get(category, 0)
        
        # Self-correction: if summary is 0.0/None but detail is non-zero, assume summary extraction failed
        if sum_val == 0.0 and det_sum != 0.0:
            print(f"Self-correcting PNC category '{category}': Summary was 0.0/None but Detail Sum was {det_sum}")
            sum_val = det_sum
            warnings.append(f"Verify the summary in bank statement. Best solution is to give a second pass the image again and tell to Google Vision to look for the Summary Box and try to extract the data, if still miss then apply the discrepancy patching with the Alert Message. Overwrote '{category}' summary with detail sum of ${det_sum:,.2f}.")
            
        diff = round(det_sum - sum_val, 2)
        reconciliation.append({
            'Category': category,
            'Summary Amount': sum_val,
            'Detail Sum': det_sum,
            'Difference': diff,
            'Items Count': det_count
        })
        
    reconciliation_df = pd.DataFrame(reconciliation)
    
    if not reconciliation_df.empty:
        print("\n=== MATHEMATICAL RECONCILIATION WITH PANDAS ===")
        print(reconciliation_df.to_string(index=False, formatters={
            'Summary Amount': lambda x: f"${x:,.2f}",
            'Detail Sum': lambda x: f"${x:,.2f}",
            'Difference': lambda x: f"${x:,.2f}"
        }))
        print()
        
        total_diff = reconciliation_df['Difference'].abs().sum()
        if total_diff < 0.01:
            print("SUCCESSFUL RECONCILIATION: The sum of details matches the Page 1 summary PERFECTLY.")
        else:
            print(f"WARNING: Total difference of ${total_diff:.2f}.")
    else:
        print("\n=== NO RECONCILIATION SUMMARY DATA AVAILABLE ===")
        
    return formatted_df, reconciliation, 1, period, warnings

def extract_boa_statement_date(p1_words=None, pdf_path=None):
    """
    Extracts statement ending date (month, 4-digit year) from Page 1 of a Bank of America statement.
    Checks under header lines like 'for April 1, 2026 to April 30, 2026' or '04/01/26 to 04/30/26'.
    Returns (statement_month, statement_year).
    """
    MONTH_MAP = {
        'jan': 1, 'january': 1, 'feb': 2, 'february': 2, 'mar': 3, 'march': 3,
        'apr': 4, 'april': 4, 'may': 5, 'jun': 6, 'june': 6,
        'jul': 7, 'july': 7, 'aug': 8, 'august': 8, 'sep': 9, 'september': 9,
        'oct': 10, 'october': 10, 'nov': 11, 'november': 11, 'dec': 12, 'december': 12
    }
    
    text_candidates = []
    
    if pdf_path:
        try:
            import fitz
            doc = fitz.open(pdf_path)
            if len(doc) > 0:
                text_candidates.append(doc[0].get_text('text'))
            doc.close()
        except Exception:
            pass
            
    if p1_words:
        words_sorted = sorted(p1_words, key=lambda w: (w.get('center_y', 0), w.get('center_x', 0)))
        text_candidates.append(' '.join(w.get('text', '') for w in words_sorted))
        
    months_pat = r'(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
    
    for text in text_candidates:
        m1 = re.search(months_pat + r'\s+\d{1,2},?\s+(20\d{2}|\d{2})', text, re.IGNORECASE)
        if m1:
            m_num = MONTH_MAP.get(m1.group(1).lower()[:3], 1)
            y_str = m1.group(2)
            y_num = int(y_str) if len(y_str) == 4 else 2000 + int(y_str)
            return m_num, y_num
            
        m2 = re.search(r'\b(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})\b', text)
        if m2:
            m_num = int(m2.group(1))
            y_str = m2.group(3)
            y_num = int(y_str) if len(y_str) == 4 else 2000 + int(y_str)
            return m_num, y_num
            
    return 1, 2026

def run_boa_pipeline(all_pages_words, pdf_path, csv_output=None):
    print("=== STARTING BANK OF AMERICA PROCESSING ===")
    
    p1_words = all_pages_words.get('page_1', [])
    stmt_month, stmt_year = extract_boa_statement_date(p1_words, pdf_path)
    print(f"--> EXTRACTED BOA STATEMENT DATE: Month={stmt_month}, Year={stmt_year}")
    
    if not p1_words:
        print("Error: Page 1 not found.")
        return
        
    p1_lines = group_words_into_lines(p1_words, y_tol=8)
    period = None
    for y, line in p1_lines:
        boa_match = re.search(r'\bfor\s+([a-z]+\s+\d{1,2}\s*,\s*\d{4}\s+to\s+[a-z]+\s+\d{1,2}\s*,\s*\d{4})', line, re.IGNORECASE)
        if boa_match:
            period = 'For ' + line[boa_match.start(1):boa_match.end(1)].strip()
            break
    if not period:
        for y, line in p1_lines:
            line_clean = line.strip()
            if line_clean.lower().startswith('for ') and 'to' in line_clean.lower() and y < 500:
                period = 'For ' + line_clean[4:].strip()
                break

    warnings = []
    summary_totals = {
        'Deposits and other credits': 0.0,
        'Withdrawals and other debits': 0.0,
        'Checks': 0.0,
        'Service fees': 0.0
    }
    
    for y, line in p1_lines:
        line_clean = line.lower()
        if 'deposits and other credits' in line_clean:
            m = re.search(r'deposits and other credits\s*(-?\d{1,3}(?:,\d{3})*\.\d{2})', line_clean)
            if m:
                summary_totals['Deposits and other credits'] = abs(float(m.group(1).replace(',', '')))
        elif 'withdrawals and other debits' in line_clean:
            m = re.search(r'withdrawals and other debits\s*(-?\d{1,3}(?:,\d{3})*\.\d{2})', line_clean)
            if m:
                summary_totals['Withdrawals and other debits'] = abs(float(m.group(1).replace(',', '')))
        elif 'checks' in line_clean:
            m = re.search(r'checks\s*(-?\d{1,3}(?:,\d{3})*\.\d{2})', line_clean)
            if m:
                summary_totals['Checks'] = abs(float(m.group(1).replace(',', '')))
        elif 'service fees' in line_clean:
            m = re.search(r'service fees\s*(-?\d{1,3}(?:,\d{3})*\.\d{2})', line_clean)
            if m:
                summary_totals['Service fees'] = abs(float(m.group(1).replace(',', '')))
                
    print("\n=== REPORT SUMMARY (PAGE 1) ===")
    for cat, val in summary_totals.items():
        if val is not None:
            print(f"  {cat}: ${val:,.2f}")
        else:
            print(f"  {cat}: None")
    print()

    details = []
    
    page_keys = sorted(all_pages_words.keys(), key=lambda k: int(k.split('_')[1]))
    for page_key in page_keys:
        page_num = int(page_key.split('_')[1])
        if page_num == 1:
            continue
            
        words = all_pages_words[page_key]
        if not words:
            continue
            
        skew = estimate_skew(words)
        corr_words = []
        for w in words:
            w_c = w.copy()
            w_c['center_y'] = w['center_y'] - w['center_x'] * skew
            corr_words.append(w_c)
            
        lines = group_words_into_lines(corr_words, y_tol=8)
        
        headers = []
        for y, text in lines:
            txt_lower = text.lower()
            if 'deposits and other credits' in txt_lower:
                headers.append((y, 'Deposits and other credits'))
            elif 'withdrawals and other debits' in txt_lower:
                headers.append((y, 'Withdrawals and other debits'))
            elif text.strip().lower() == 'checks' or (text.strip().lower().startswith('checks') and len(text.strip()) < 15):
                headers.append((y, 'Checks'))
            elif 'service fees' in txt_lower:
                headers.append((y, 'Service fees'))
            elif any(k in txt_lower for k in ['daily ledger balances', 'preferred rewards', 'business advantage']):
                if y > 400:
                    headers.append((y, 'END'))
                    
        headers = sorted(headers, key=lambda h: h[0])
        
        segments = []
        for i in range(len(headers)):
            y_start, cat = headers[i]
            if cat == 'END':
                break
            y_end = 9999.0
            if i + 1 < len(headers):
                y_end = headers[i+1][0]
            segments.append((y_start, y_end, cat))
            
        for y_start, y_end, cat in segments:
            seg_words = [w for w in corr_words if y_start <= w['center_y'] < y_end]
            
            if cat == 'Checks':
                col1_words = [w for w in seg_words if w['center_x'] < 650]
                col2_words = [w for w in seg_words if w['center_x'] >= 650]
                
                for col_words in [col1_words, col2_words]:
                    col_lines = group_words_into_lines(col_words, y_tol=8)
                    current_tx = None
                    for y, text in col_lines:
                        if any(h in text for h in ['Date Description Amount', 'Subtotal for card', 'Total withdrawals', 'Average ledger', 'Total checks', 'Total # of checks']):
                            continue
                        match_chk = re.match(r'^(\d{2}/\d{2}/\d{2})\s+(\d+)\s+(-?\d{1,3}(?:,\d{3})*\.\d{2})$', text)
                        if match_chk:
                            date = match_chk.group(1)
                            chk_num = match_chk.group(2)
                            amount = abs(clean_amount(match_chk.group(3)))
                            
                            current_tx = {
                                'date': date,
                                'amount': amount,
                                'description': f"Check {chk_num}",
                                'category': 'Checks'
                            }
                            details.append(current_tx)
                        else:
                            if current_tx and not any(k in text for k in ['Total', 'Subtotal', 'balance']):
                                current_tx['description'] += " " + text.strip()
            else:
                seg_lines = group_words_into_lines(seg_words, y_tol=8)
                current_tx = None
                last_date = None
                boa_skip_terms = [
                    'total', 'subtotal', 'balance', 'continued', 'credits $', 'debits $',
                    'deposits and other credits', 'withdrawals and other debits',
                    'other credits', 'other debits', 'service fees', 'page '
                ]
                for y, text in seg_lines:
                    txt_low = text.lower().strip()
                    if any(h in text for h in ['Date Description Amount', 'Subtotal for card', 'Total withdrawals', 'Average ledger']):
                        continue
                    if text.strip().startswith('Card account #') or re.match(r'^page\s+\d+\s+of\s+\d+', txt_low):
                        continue
                        
                    match_full = re.match(r'^(\d{2}/\d{2}/\d{2})\s+(.*)\s+(-?\d{1,3}(?:,\d{3})*\.\d{2})$', text)
                    match_nodate = re.match(r'^(.*?)\s+(-?\d{1,3}(?:,\d{3})*\.\d{2})$', text)

                    if match_full:
                        date = match_full.group(1)
                        desc = match_full.group(2).strip()
                        amount = abs(clean_amount(match_full.group(3)))
                        last_date = date
                        
                        current_tx = {
                            'date': date,
                            'amount': amount,
                            'description': desc,
                            'category': cat
                        }
                        details.append(current_tx)
                    elif match_nodate and last_date and not any(k in txt_low for k in boa_skip_terms):
                        desc = match_nodate.group(1).strip()
                        amount = abs(clean_amount(match_nodate.group(2)))
                        
                        if re.search(r'[a-zA-Z]{2,}', desc):
                            current_tx = {
                                'date': last_date,
                                'amount': amount,
                                'description': desc,
                                'category': cat
                            }
                            details.append(current_tx)
                    else:
                        if current_tx and not any(k in txt_low for k in boa_skip_terms):
                            current_tx['description'] += " " + text.strip()
                            
    for t in details:
        date_str = t['date'].replace('-', '')
        match_full = re.search(r'(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})', date_str)
        if match_full:
            m_int = int(match_full.group(1))
            d_int = int(match_full.group(2))
            y_str = match_full.group(3)
            y_int = int(y_str) if len(y_str) == 4 else 2000 + int(y_str)
            t['date'] = f"{m_int:02d}/{d_int:02d}/{y_int}"
        else:
            match_short = re.search(r'(\d{1,2})/(\d{1,2})', date_str)
            if match_short:
                m_int = int(match_short.group(1))
                d_int = int(match_short.group(2))
                if stmt_month and m_int > stmt_month:
                    tx_year = stmt_year - 1
                else:
                    tx_year = stmt_year
                t['date'] = f"{m_int:02d}/{d_int:02d}/{tx_year}"
            else:
                t['date'] = f"01/01/{stmt_year}"
                
        t['description'] = re.sub(r'\s+', ' ', t['description']).strip()
        
    df = pd.DataFrame(details)
    formatted_df = format_df_to_standard_columns(df)
    save_dataframe_to_csv(formatted_df, csv_output)
    
    if len(df) > 0:
        df_sums = df.groupby('category')['amount'].sum().to_dict()
        df_counts = df.groupby('category').size().to_dict()
    else:
        df_sums = {}
        df_counts = {}
        
    reconciliation = []
    all_categories = set(summary_totals.keys()) | set(df_sums.keys())
    for category in all_categories:
        sum_val = summary_totals.get(category, 0.0)
        if sum_val is None:
            sum_val = 0.0
        det_sum = df_sums.get(category, 0.0)
        det_count = df_counts.get(category, 0)
        
        # Self-correction: if summary is 0.0/None but detail is non-zero, assume summary extraction failed
        if sum_val == 0.0 and det_sum != 0.0:
            print(f"Self-correcting BOA category '{category}': Summary was 0.0/None but Detail Sum was {det_sum}")
            sum_val = det_sum
            warnings.append(f"Verify the summary in bank statement. Best solution is to give a second pass the image again and tell to Google Vision to look for the Summary Box and try to extract the data, if still miss then apply the discrepancy patching with the Alert Message. Overwrote '{category}' summary with detail sum of ${det_sum:,.2f}.")
            
        diff = round(det_sum - sum_val, 2)
        reconciliation.append({
            'Category': category,
            'Summary Amount': sum_val,
            'Detail Sum': det_sum,
            'Difference': diff,
            'Items Count': det_count
        })
        
    reconciliation_df = pd.DataFrame(reconciliation)
    
    if not reconciliation_df.empty:
        print("\n=== MATHEMATICAL RECONCILIATION WITH PANDAS ===")
        print(reconciliation_df.to_string(index=False, formatters={
            'Summary Amount': lambda x: f"${x:,.2f}",
            'Detail Sum': lambda x: f"${x:,.2f}",
            'Difference': lambda x: f"${x:,.2f}"
        }))
        print()
        
        total_diff = reconciliation_df['Difference'].abs().sum()
        if total_diff < 0.01:
            print("SUCCESSFUL RECONCILIATION: The sum of details matches the Page 1 summary PERFECTLY.")
        else:
            print(f"WARNING: Total difference of ${total_diff:.2f}.")
    else:
        print("\n=== NO RECONCILIATION SUMMARY DATA AVAILABLE ===")
        
    return formatted_df, reconciliation, 1, period, warnings

def extract_td_statement_date(p1_words=None, pdf_path=None):
    """
    Extracts statement period dates (start_month, start_year, end_month, end_year)
    from Page 1 of a TD Bank statement.
    Checks near 'Statement Period: Jan 12 2025-Feb 11 2025'.
    Returns (start_month, start_year, end_month, end_year).
    """
    MONTH_MAP = {
        'jan': 1, 'january': 1, 'feb': 2, 'february': 2, 'mar': 3, 'march': 3,
        'apr': 4, 'april': 4, 'may': 5, 'jun': 6, 'june': 6,
        'jul': 7, 'july': 7, 'aug': 8, 'august': 8, 'sep': 9, 'september': 9,
        'oct': 10, 'october': 10, 'nov': 11, 'november': 11, 'dec': 12, 'december': 12
    }
    
    text_candidates = []
    
    if pdf_path:
        try:
            import fitz
            doc = fitz.open(pdf_path)
            if len(doc) > 0:
                text_candidates.append(doc[0].get_text('text'))
            doc.close()
        except Exception:
            pass
            
    if p1_words:
        words_sorted = sorted(p1_words, key=lambda w: (w.get('center_y', 0), w.get('center_x', 0)))
        text_candidates.append(' '.join(w.get('text', '') for w in words_sorted))
        
    months_pat = r'(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
    
    for text in text_candidates:
        m1 = re.search(
            months_pat + r'\s+\d{1,2}\s+(20\d{2}|\d{2})\s*(?:-|to|through)\s*' + months_pat + r'\s+\d{1,2}\s+(20\d{2}|\d{2})',
            text, re.IGNORECASE
        )
        if m1:
            sm = MONTH_MAP.get(m1.group(1).lower()[:3], 1)
            sy_str = m1.group(2)
            sy = int(sy_str) if len(sy_str) == 4 else 2000 + int(sy_str)
            em = MONTH_MAP.get(m1.group(3).lower()[:3], 2)
            ey_str = m1.group(4)
            ey = int(ey_str) if len(ey_str) == 4 else 2000 + int(ey_str)
            return sm, sy, em, ey
            
        m2 = re.search(r'(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})\s*(?:-|to|through)\s*(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})', text)
        if m2:
            sm = int(m2.group(1))
            sy_str = m2.group(3)
            sy = int(sy_str) if len(sy_str) == 4 else 2000 + int(sy_str)
            em = int(m2.group(4))
            ey_str = m2.group(6)
            ey = int(ey_str) if len(ey_str) == 4 else 2000 + int(ey_str)
            return sm, sy, em, ey

        m3 = re.search(months_pat + r'\s+\d{1,2}\s*,?\s*(20\d{2}|\d{2})', text, re.IGNORECASE)
        if m3:
            m_num = MONTH_MAP.get(m3.group(1).lower()[:3], 1)
            y_str = m3.group(2)
            y_num = int(y_str) if len(y_str) == 4 else 2000 + int(y_str)
            return m_num, y_num, m_num, y_num
            
    return 1, 2025, 2, 2025

def run_td_pipeline(all_pages_words, pdf_path, csv_output=None):
    print("=== STARTING TD BANK PROCESSING ===")
    
    p1_words = all_pages_words.get('page_1', [])
    if not p1_words:
        print("Error: Page 1 not found.")
        return
        
    start_month, start_year, end_month, end_year = extract_td_statement_date(p1_words, pdf_path)
    print(f"--> EXTRACTED TD STATEMENT PERIOD: {start_month}/{start_year} to {end_month}/{end_year}")
    
    def format_td_date(date_str):
        m = re.match(r'(\d{1,2})/(\d{1,2})', date_str)
        if not m:
            return f"01/01/{end_year}"
        m_int = int(m.group(1))
        d_int = int(m.group(2))
        
        if start_month and end_month and start_year and end_year:
            if m_int == start_month:
                tx_year = start_year
            elif m_int == end_month:
                tx_year = end_year
            elif start_month > end_month:
                if m_int >= start_month:
                    tx_year = start_year
                else:
                    tx_year = end_year
            else:
                if m_int > end_month:
                    tx_year = end_year - 1
                else:
                    tx_year = end_year
        else:
            tx_year = 2025
            
        return f"{m_int:02d}/{d_int:02d}/{tx_year}"

    period = None
    all_p1_lines = group_words_into_lines(p1_words, y_tol=8)
    for y, line in all_p1_lines:
        td_match = re.search(r'Statement\s+Period\s*:\s*(.*)', line, re.IGNORECASE)
        if td_match:
            period = f"Statement Period {td_match.group(1).strip()}"
            break

    left_p1 = [w for w in p1_words if w['center_x'] < 600 and w['center_y'] < 800]
    left_p1_lines = group_words_into_lines(left_p1, y_tol=8)
    warnings = []
    summary_totals = {
        'Electronic Deposits': 0.0,
        'Electronic Payments': 0.0,
        'Service Charges': 0.0
    }
    for y, line in left_p1_lines:
        line_clean = line.lower()
        if 'electronic deposits' in line_clean:
            amt = clean_amount(line.split('Deposits')[-1])
            if amt: summary_totals['Electronic Deposits'] = amt
        elif 'electronic payments' in line_clean:
            amt = clean_amount(line.split('Payments')[-1])
            if amt: summary_totals['Electronic Payments'] = amt
        elif 'service charges' in line_clean:
            amt = clean_amount(line.split('Charges')[-1])
            if amt: summary_totals['Service Charges'] = amt
            
    print("\n=== REPORT SUMMARY (PAGE 1) ===")
    for cat, val in summary_totals.items():
        print(f"  {cat}: ${val:,.2f}")
    print()
    
    details = []
    active_cat = None
    
    page_keys = sorted(all_pages_words.keys(), key=lambda k: int(k.split('_')[1]))
    for page_key in page_keys:
        page_num = int(page_key.split('_')[1])
        words = all_pages_words[page_key]
        if not words:
            continue
            
        if page_num == 1:
            page_words = [w for w in words if w['center_y'] >= 800]
        else:
            page_words = [w for w in words if 400 <= w['center_y'] < 1450]
            
        if not page_words:
            continue
            
        skew = estimate_skew(page_words)
        corr_words = []
        for w in page_words:
            w_c = w.copy()
            w_c['center_y'] = w['center_y'] - w['center_x'] * skew
            corr_words.append(w_c)
            
        lines = group_words_into_lines(corr_words, y_tol=8)
        
        headers = []
        for y, text in lines:
            txt_lower = text.lower()
            if 'electronic deposits' in txt_lower and 'summary' not in txt_lower and 'subtotal' not in txt_lower:
                headers.append((y, 'Electronic Deposits'))
            elif 'electronic payments' in txt_lower and 'summary' not in txt_lower and 'subtotal' not in txt_lower:
                headers.append((y, 'Electronic Payments'))
            elif 'service charges' in txt_lower and 'summary' not in txt_lower and 'subtotal' not in txt_lower:
                headers.append((y, 'Service Charges'))
            elif 'daily balance summary' in txt_lower:
                headers.append((y, 'END'))
        
        headers = sorted(headers, key=lambda h: h[0])
        segments = []
        
        prev_y = 0.0
        for y, cat in headers:
            if active_cat and y > prev_y:
                segments.append((prev_y, y, active_cat))
            prev_y = y
            active_cat = cat if cat != 'END' else None
            
        if active_cat and prev_y < 9999.0:
            segments.append((prev_y, 9999.0, active_cat))
            
        for y_start, y_end, cat in segments:
            seg_words = [w for w in corr_words if y_start <= w['center_y'] < y_end]
            
            date_words = [w for w in seg_words if w['center_x'] < 250]
            date_lines = group_words_into_lines(date_words, y_tol=8)
            dates = []
            for y_d, txt_d in date_lines:
                txt_clean = txt_d.replace(' ', '')
                if re.match(r'^\d{2}/\d{2}$', txt_clean):
                    dates.append({'y': y_d, 'text': txt_clean})
                    
            amt_words = [w for w in seg_words if w['center_x'] >= 1000]
            amt_lines = group_words_into_lines(amt_words, y_tol=8)
            amounts = []
            for y_a, txt_a in amt_lines:
                val = clean_amount(txt_a)
                if val is not None:
                    closest_line = min(lines, key=lambda l: abs(l[0] - y_a))
                    closest_txt_lower = closest_line[1].lower()
                    if any(k in closest_txt_lower for k in ['subtotal', 'total', 'balance', 'page', 'carried forward', 'brought forward']):
                        continue
                    amounts.append({'y': y_a, 'value': val})
                    
            if len(dates) == len(amounts) and len(dates) > 0:
                for i in range(len(dates)):
                    y_min = (dates[i-1]['y'] + dates[i]['y'])/2 if i > 0 else y_start
                    y_max = (dates[i]['y'] + dates[i+1]['y'])/2 if i+1 < len(dates) else y_end
                    
                    desc_w = [w for w in seg_words if 250 <= w['center_x'] < 1000 and y_min <= w['center_y'] < y_max]
                    desc_lines = group_words_into_lines(desc_w, y_tol=8)
                    desc_str = ' '.join(line_txt for _, line_txt in desc_lines).strip()
                    
                    details.append({
                        'date': format_td_date(dates[i]['text']),
                        'amount': amounts[i]['value'],
                        'description': desc_str,
                        'category': cat
                    })
                
    df = pd.DataFrame(details)
    formatted_df = format_df_to_standard_columns(df)
    save_dataframe_to_csv(formatted_df, csv_output)
    
    if len(df) > 0:
        df_sums = df.groupby('category')['amount'].sum().to_dict()
        df_counts = df.groupby('category').size().to_dict()
    else:
        df_sums = {}
        df_counts = {}
        
    reconciliation = []
    all_categories = set(summary_totals.keys()) | set(df_sums.keys())
    for category in all_categories:
        sum_val = summary_totals.get(category, 0.0)
        if sum_val is None:
            sum_val = 0.0
        det_sum = df_sums.get(category, 0.0)
        det_count = df_counts.get(category, 0)
        
        # Self-correction: if summary is 0.0/None but detail is non-zero, assume summary extraction failed
        if sum_val == 0.0 and det_sum != 0.0:
            print(f"Self-correcting TD category '{category}': Summary was 0.0/None but Detail Sum was {det_sum}")
            sum_val = det_sum
            warnings.append(f"Verify the summary in bank statement. Best solution is to give a second pass the image again and tell to Google Vision to look for the Summary Box and try to extract the data, if still miss then apply the discrepancy patching with the Alert Message. Overwrote '{category}' summary with detail sum of ${det_sum:,.2f}.")
            
        diff = round(det_sum - sum_val, 2)
        reconciliation.append({
            'Category': category,
            'Summary Amount': sum_val,
            'Detail Sum': det_sum,
            'Difference': diff,
            'Items Count': det_count
        })
        
    reconciliation_df = pd.DataFrame(reconciliation)
    
    if not reconciliation_df.empty:
        print("\n=== MATHEMATICAL RECONCILIATION WITH PANDAS (TD BANK) ===")
        print(reconciliation_df.to_string(index=False, formatters={
            'Summary Amount': lambda x: f"${x:,.2f}",
            'Detail Sum': lambda x: f"${x:,.2f}",
            'Difference': lambda x: f"${x:,.2f}"
        }))
        print()
        
        total_diff = reconciliation_df['Difference'].abs().sum()
        if total_diff < 0.01:
            print("SUCCESSFUL RECONCILIATION: The sum of details matches the Page 1 summary PERFECTLY.")
        else:
            print(f"WARNING: Total difference of ${total_diff:.2f}.")
    else:
        print("\n=== NO RECONCILIATION SUMMARY DATA AVAILABLE ===")
        
    return formatted_df, reconciliation, 1, period, warnings

def extract_truist_statement_date(p1_words=None, pdf_path=None):
    """
    Extracts statement ending date (month, 4-digit year) from Page 1 of a Truist statement.
    Checks under header titles like 'Your account statement' / 'For MM/DD/YYYY'.
    Returns (statement_month, statement_year).
    """
    text_candidates = []
    
    if pdf_path:
        try:
            import fitz
            doc = fitz.open(pdf_path)
            if len(doc) > 0:
                text_candidates.append(doc[0].get_text('text'))
            doc.close()
        except Exception:
            pass
            
    if p1_words:
        words_sorted = sorted(p1_words, key=lambda w: (w.get('center_y', 0), w.get('center_x', 0)))
        text_candidates.append(' '.join(w.get('text', '') for w in words_sorted))
        
    for text in text_candidates:
        m = re.search(r'for\s+(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})', text, re.IGNORECASE)
        if m:
            m_num = int(m.group(1))
            y_str = m.group(3)
            y_num = int(y_str) if len(y_str) == 4 else 2000 + int(y_str)
            return m_num, y_num
            
        m_general = re.search(r'\b(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})\b', text)
        if m_general:
            m_num = int(m_general.group(1))
            y_str = m_general.group(3)
            y_num = int(y_str) if len(y_str) == 4 else 2000 + int(y_str)
            return m_num, y_num
            
    return 1, 2025

def run_truist_pipeline(all_pages_words, pdf_path, csv_output=None):
    print("=== STARTING TRUIST BANK PROCESSING ===")
    
    p1_words = all_pages_words.get('page_1', [])
    if not p1_words:
        print("Error: Page 1 not found.")
        return
        
    stmt_month, stmt_year = extract_truist_statement_date(p1_words, pdf_path)
    print(f"--> EXTRACTED TRUIST STATEMENT DATE: Month={stmt_month}, Year={stmt_year}")
    
    def format_truist_date(date_str):
        m = re.match(r'(\d{1,2})/(\d{1,2})', date_str)
        if not m:
            return f"01/01/{stmt_year}"
        m_int = int(m.group(1))
        d_int = int(m.group(2))
        
        if stmt_month and m_int > stmt_month:
            tx_year = stmt_year - 1
        else:
            tx_year = stmt_year
            
        return f"{m_int:02d}/{d_int:02d}/{tx_year}"

    left_words = [w for w in p1_words if w['center_x'] < 400 and w['center_y'] < 800]
    right_words = [w for w in p1_words if 400 <= w['center_x'] < 700 and w['center_y'] < 800]
    left_lines = group_words_into_lines(left_words, y_tol=8)
    right_lines = group_words_into_lines(right_words, y_tol=8)
    
    warnings = []
    period = None
    all_p1_lines = group_words_into_lines(p1_words, y_tol=8)
    for y, line in all_p1_lines:
        truist_match = re.search(r'\bFor\s+(\d{2}/\d{2}/\d{4})\b', line, re.IGNORECASE)
        if truist_match:
            period = f"For {truist_match.group(1)}"
            break
    if not period:
        for y, line in all_p1_lines:
            line_clean = line.strip()
            if line_clean.lower().startswith('for ') and y < 600:
                period = 'For ' + line_clean[4:].strip()
                break

    y_summary_start = None
    y_checks_start = None
    for w in p1_words:
        w_lower = w['text'].lower()
        if w_lower == 'summary' and w['center_x'] < 300:
            y_summary_start = w['center_y']
        if w_lower == 'checks' and w['center_x'] < 300:
            y_checks_start = w['center_y']
            
    summary_totals = {
        'Checks': 0.0,
        'Other withdrawals, debits and service charges': 0.0,
        'Deposits, credits and interest': 0.0
    }
    if y_summary_start is not None and y_checks_start is not None:
        lbl_lines = [(y, txt) for y, txt in left_lines if y_summary_start <= y < y_checks_start]
        val_lines = [(y, txt) for y, txt in right_lines if y_summary_start <= y < y_checks_start]
        
        for lbl_y, lbl_txt in lbl_lines:
            lbl_clean = lbl_txt.lower()
            if not val_lines: continue
            closest_val = min(val_lines, key=lambda v: abs(v[0] - lbl_y))
            val = clean_amount(closest_val[1])
            if val is not None:
                val = abs(val)
            if 'checks' in lbl_clean:
                summary_totals['Checks'] = val
            elif 'other withdrawals' in lbl_clean:
                summary_totals['Other withdrawals, debits and service charges'] = val
            elif 'deposits' in lbl_clean:
                summary_totals['Deposits, credits and interest'] = val
                
    print("\n=== REPORT SUMMARY (PAGE 1) ===")
    for cat, val in summary_totals.items():
        print(f"  {cat}: ${val:,.2f}")
    print()
    
    details = []
    active_cat = None
    
    page_keys = sorted(all_pages_words.keys(), key=lambda k: int(k.split('_')[1]))
    for page_key in page_keys:
        page_num = int(page_key.split('_')[1])
        words = all_pages_words[page_key]
        if not words:
            continue
            
        if page_num == 1:
            page_words = [w for w in words if w['center_y'] >= 800]
        else:
            page_words = [w for w in words if 100 <= w['center_y'] < 1550]
            
        if not page_words:
            continue
            
        skew = estimate_skew_wf(page_words)
        corr_words = []
        for w in page_words:
            w_c = w.copy()
            w_c['center_y'] = w['center_y'] - w['center_x'] * skew
            corr_words.append(w_c)
            
        lines = group_words_into_lines(corr_words, y_tol=8)
        
        headers = []
        for y, text in lines:
            txt_lower = text.lower()
            txt_clean_header = re.sub(r'\s*,\s*', ',', txt_lower)
            if text.strip() == 'Checks' or (text.strip().startswith('Checks') and len(text.strip()) < 15):
                headers.append((y, 'Checks'))
            elif 'other withdrawals' in txt_clean_header and 'debits' in txt_clean_header:
                headers.append((y, 'Other withdrawals, debits and service charges'))
            elif 'deposits' in txt_clean_header and 'credits' in txt_clean_header and 'interest' in txt_clean_header:
                headers.append((y, 'Deposits, credits and interest'))
            elif 'daily balance summary' in txt_clean_header:
                headers.append((y, 'END'))
                
        headers = sorted(headers, key=lambda h: h[0])
        segments = []
        
        prev_y = 0.0
        for y, cat in headers:
            if active_cat and y > prev_y:
                segments.append((prev_y, y, active_cat))
            prev_y = y
            active_cat = cat if cat != 'END' else None
            
        if active_cat and prev_y < 9999.0:
            segments.append((prev_y, 9999.0, active_cat))
            
        for y_start, y_end, cat in segments:
            if cat == 'Checks':
                checks_words = [w for w in corr_words if y_start <= w['center_y'] < y_end]
                col1_w = [w for w in checks_words if w['center_x'] < 440]
                col2_w = [w for w in checks_words if 440 <= w['center_x'] < 850]
                col3_w = [w for w in checks_words if w['center_x'] >= 850]
                
                for col_w in [col1_w, col2_w, col3_w]:
                    col_lines = group_words_into_lines(col_w, y_tol=8)
                    for y, line in col_lines:
                        if any(h in line for h in ['DATE', 'CHECK', 'AMOUNT', 'Total', 'checks']):
                            continue
                        match_chk = re.match(r'^(\d{2}/\d{2})\s+(\d+)\s+(\d{1,3}(?:,\d{3})*\.\d{2})$', line)
                        if match_chk:
                            date_str = match_chk.group(1)
                            chk_num = match_chk.group(2)
                            amount = clean_amount(match_chk.group(3))
                            details.append({
                                'date': format_truist_date(date_str),
                                'amount': amount,
                                'description': f"Check {chk_num}",
                                'category': 'Checks'
                            })
            else:
                seg_words = [w for w in corr_words if y_start <= w['center_y'] < y_end]
                
                date_words = [w for w in seg_words if w['center_x'] < 100]
                date_lines = group_words_into_lines(date_words, y_tol=8)
                dates = []
                for y_d, txt_d in date_lines:
                    txt_clean = txt_d.replace(' ', '')
                    if re.match(r'^\d{2}/\d{2}$', txt_clean):
                        dates.append({'y': y_d, 'text': txt_clean})
                        
                amt_words = [w for w in seg_words if w['center_x'] >= 1000]
                amt_lines = group_words_into_lines(amt_words, y_tol=8)
                amounts = []
                for y_a, txt_a in amt_lines:
                    val = clean_amount(txt_a)
                    if val is not None:
                        closest_line = min(lines, key=lambda l: abs(l[0] - y_a))
                        closest_txt_lower = closest_line[1].lower()
                        if any(k in closest_txt_lower for k in ['subtotal', 'total', 'balance', 'page', 'carried forward', 'brought forward']):
                            continue
                        amounts.append({'y': y_a, 'value': val})
                        
                if len(dates) == len(amounts) and len(dates) > 0:
                    for i in range(len(dates)):
                        y_min = (dates[i-1]['y'] + dates[i]['y'])/2 if i > 0 else y_start
                        y_max = (dates[i]['y'] + dates[i+1]['y'])/2 if i+1 < len(dates) else y_end
                        
                        desc_w = [w for w in seg_words if 100 <= w['center_x'] < 1000 and y_min <= w['center_y'] < y_max]
                        desc_lines = group_words_into_lines(desc_w, y_tol=8)
                        desc_str = ' '.join(line_txt for _, line_txt in desc_lines).strip()
                        
                        details.append({
                            'date': format_truist_date(dates[i]['text']),
                            'amount': amounts[i]['value'],
                            'description': desc_str,
                            'category': cat
                        })
                        
    df = pd.DataFrame(details)
    formatted_df = format_df_to_standard_columns(df)
    save_dataframe_to_csv(formatted_df, csv_output)
    
    if len(df) > 0:
        df_sums = df.groupby('category')['amount'].sum().to_dict()
        df_counts = df.groupby('category').size().to_dict()
    else:
        df_sums = {}
        df_counts = {}
        
    reconciliation = []
    all_categories = set(summary_totals.keys()) | set(df_sums.keys())
    for category in all_categories:
        sum_val = summary_totals.get(category, 0.0)
        if sum_val is None:
            sum_val = 0.0
        det_sum = df_sums.get(category, 0.0)
        det_count = df_counts.get(category, 0)
        
        # Self-correction: if summary is 0.0/None but detail is non-zero, assume summary extraction failed
        if sum_val == 0.0 and det_sum != 0.0:
            print(f"Self-correcting Truist category '{category}': Summary was 0.0/None but Detail Sum was {det_sum}")
            sum_val = det_sum
            warnings.append(f"Verify the summary in bank statement. Best solution is to give a second pass the image again and tell to Google Vision to look for the Summary Box and try to extract the data, if still miss then apply the discrepancy patching with the Alert Message. Overwrote '{category}' summary with detail sum of ${det_sum:,.2f}.")
            
        diff = round(det_sum - sum_val, 2)
        reconciliation.append({
            'Category': category,
            'Summary Amount': sum_val,
            'Detail Sum': det_sum,
            'Difference': diff,
            'Items Count': det_count
        })
        
    reconciliation_df = pd.DataFrame(reconciliation)
    
    if not reconciliation_df.empty:
        print("\n=== MATHEMATICAL RECONCILIATION WITH PANDAS (TRUIST BANK) ===")
        print(reconciliation_df.to_string(index=False, formatters={
            'Summary Amount': lambda x: f"${x:,.2f}",
            'Detail Sum': lambda x: f"${x:,.2f}",
            'Difference': lambda x: f"${x:,.2f}"
        }))
        print()
        
        total_diff = reconciliation_df['Difference'].abs().sum()
        if total_diff < 0.01:
            print("SUCCESSFUL RECONCILIATION: The sum of details matches the Page 1 summary PERFECTLY.")
        else:
            print(f"WARNING: Total difference of ${total_diff:.2f}.")
    else:
        print("\n=== NO RECONCILIATION SUMMARY DATA AVAILABLE ===")
        
    return formatted_df, reconciliation, 1, period, warnings

def run_extraction(pdf_path, temp_dir, create_csv=False, use_history=False, client_history_fetcher=None, parent_name=None):
    convert_pdf_to_png(pdf_path, temp_dir)
    
    client = get_vision_client()
    
    p1_png = os.path.join(temp_dir, "page_1.png")
    if not os.path.exists(p1_png):
        raise FileNotFoundError("Could not find Page 1 image.")
        
    p1_words = ocr_page_to_words(client, p1_png)
    bank_type = detect_bank(p1_words)
    if not bank_type:
        raise ValueError("The uploaded document is not a supported bank statement. Please upload a Wells Fargo, Bank of America, TD Bank, Truist, or PNC statement.")
    print(f"\n--> DETECTED BANK: {bank_type}")
    
    bus_name = extract_business_name(p1_words)
    csv_filename = CSV_OUTPUT
    if bus_name:
        clean_bus_name = sanitize_filename(bus_name)
        if clean_bus_name:
            csv_filename = f"{clean_bus_name}.csv"
            print(f"--> EXTRACTED BUSINESS NAME: '{bus_name}' -> Filename: '{csv_filename}'")
            
    csv_output_path = os.path.join(temp_dir, csv_filename) if create_csv else None
    
    png_files = sorted(glob.glob(os.path.join(temp_dir, "page_*.png")))
    all_pages_words = {'page_1': p1_words}
    
    for png_path in png_files:
        page_name = os.path.basename(png_path).replace(".png", "")
        if page_name == 'page_1':
            continue
        words = ocr_page_to_words(client, png_path)
        all_pages_words[page_name] = words
        
    if bank_type == 'WELLS_FARGO':
        formatted_df, reconciliation, summary_page, period, warnings = run_wells_fargo_pipeline(all_pages_words, pdf_path, csv_output_path)
    elif bank_type == 'BANK_OF_AMERICA':
        formatted_df, reconciliation, summary_page, period, warnings = run_boa_pipeline(all_pages_words, pdf_path, csv_output_path)
    elif bank_type == 'TD_BANK':
        formatted_df, reconciliation, summary_page, period, warnings = run_td_pipeline(all_pages_words, pdf_path, csv_output_path)
    elif bank_type == 'TRUIST':
        formatted_df, reconciliation, summary_page, period, warnings = run_truist_pipeline(all_pages_words, pdf_path, csv_output_path)
    else:
        formatted_df, reconciliation, summary_page, period, warnings = run_pnc_pipeline(all_pages_words, pdf_path, csv_output_path)
        
    import base64
    summary_img_path = os.path.join(temp_dir, f"page_{summary_page}.png")
    summary_page_image_b64 = ""
    if os.path.exists(summary_img_path):
        with open(summary_img_path, "rb") as img_file:
            summary_page_image_b64 = base64.b64encode(img_file.read()).decode('utf-8')
            
    # Assign account codes: defaults vs transaction history matching
    default_withdrawal = "656" if (bus_name and "payano" in bus_name.lower()) else "500"
    
    history_rules = []
    if use_history and client_history_fetcher:
        try:
            import inspect
            sig = inspect.signature(client_history_fetcher)
            if len(sig.parameters) >= 2:
                history_rules = client_history_fetcher(bus_name or "DEFAULT", parent_name)
            else:
                history_rules = client_history_fetcher(bus_name or "DEFAULT")
            print(f"--> [GL MATCHING] Loaded {len(history_rules)} transaction history rules for '{bus_name or 'DEFAULT'}' (Parent: '{parent_name}')")
        except Exception as e:
            print(f"--> [GL MATCHING] Error fetching history rules: {e}")

    mapped_accounts = []
    mapped_names = []
    mapped_confidences = []
    mapped_sources = []
    mapped_matched_descs = []  # matched rule description → Reference field fallback

    for _, row in formatted_df.iterrows():
        dep_val = row.get("Deposits")
        has_dep = pd.notnull(dep_val) and str(dep_val).strip() != "" and str(dep_val).lower() not in ["none", "nan", "null"]
        raw_desc = str(row.get("description") or row.get("Description") or "")
        
        if use_history and history_rules:
            acct_num, acct_name, conf, matched_desc = match_gl_account(
                raw_desc=raw_desc,
                history_rules=history_rules,
                default_deposit="260",
                default_withdrawal=default_withdrawal,
                is_deposit=has_dep
            )
            mapped_accounts.append(acct_num)
            mapped_names.append(acct_name)
            mapped_confidences.append(conf)
            mapped_sources.append("Matched" if conf > 0 else "Default")
            mapped_matched_descs.append(matched_desc)
        else:
            mapped_accounts.append("260" if has_dep else default_withdrawal)
            mapped_names.append("Default Deposit" if has_dep else "Default Expense")
            mapped_confidences.append(0.0)
            mapped_sources.append("Default")
            mapped_matched_descs.append("")

    formatted_df["account"] = mapped_accounts
    formatted_df["account_name"] = mapped_names
    formatted_df["match_confidence"] = mapped_confidences
    formatted_df["match_source"] = mapped_sources
    formatted_df["matched_description"] = mapped_matched_descs

    # Convert NaN to None for JSON compliance
    clean_df = formatted_df.astype(object).where(pd.notnull(formatted_df), None)
    return {
        "bank_type": bank_type,
        "business_name": bus_name,
        "period": period,
        "transactions": clean_df.to_dict(orient='records'),
        "reconciliation": reconciliation,
        "summary_page": summary_page,
        "summary_page_image": summary_page_image_b64,
        "warnings": warnings
    }

def group_words_to_lines(words, y_tol=10):
    sorted_words = sorted(words, key=lambda w: w['center_y'])
    lines = []
    for w in sorted_words:
        placed = False
        for line in lines:
            avg_y = sum(item['center_y'] for item in line) / len(line)
            if abs(w['center_y'] - avg_y) <= y_tol:
                line.append(w)
                placed = True
                break
        if not placed:
            lines.append([w])
            
    result = []
    for line in lines:
        sorted_line = sorted(line, key=lambda w: w['x_min'])
        avg_y = sum(w['center_y'] for w in sorted_line) / len(sorted_line)
        result.append((avg_y, sorted_line))
    return sorted(result, key=lambda x: x[0])

def _is_invalid_check_payee(text: str) -> bool:
    """Returns True if OCR payee looks like a date, pure number, bank label, or garbage."""
    if not text:
        return True
    s = str(text).strip()
    if len(s) < 3:
        return True
    # Dates like 11/25/201, 11/25/26, 11-25-2026
    if re.match(r'^[\d\s/\-.,:$=]+$', s):
        return True
    if re.search(r'^\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}$', s):
        return True
    # Must contain at least 3 letters
    if len(re.findall(r'[A-Za-z]', s)) < 3:
        return True
    low = s.lower()
    if low in ('date', 'dollars', 'pay to the order of', 'to the order of', 'order of', 'check', 'memo', 'for'):
        return True
    if low.startswith('to order') or low.startswith('pay to') or 'order of' in low:
        return True
    return False


def _vision_fallback_read_check_payee(png_path: str) -> tuple[str | None, str | None]:
    """
    Uses GPT-4o-mini Vision as a low-cost fallback ONLY for the few handwritten/garbled checks
    where standard OCR fails to read the 'PAY TO THE ORDER OF' line.
    Returns (payee, check_number).
    """
    api_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if not api_key or not png_path or not os.path.exists(png_path):
        return (None, None)
    try:
        import base64
        import json
        import urllib.request

        with open(png_path, "rb") as img_f:
            b64_img = base64.b64encode(img_f.read()).decode("utf-8")

        mime = "image/jpeg" if png_path.lower().endswith((".jpg", ".jpeg")) else "image/png"
        payload = {
            "model": "gpt-4o-mini",
            "temperature": 0.0,
            "max_tokens": 120,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are an expert bank check OCR reader specialized in handwritten cursive payees. "
                        "Return ONLY JSON with keys 'payee' (the person or company written on the 'PAY TO THE ORDER OF' line) "
                        "and 'check_number' (top-right check number digits). "
                        "NEVER return the date, dollar amount, memo line, or the payer company name at the top-left."
                    )
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Extract the exact payee name from the 'PAY TO THE ORDER OF' line and the check number."},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64_img}", "detail": "high"}}
                    ]
                }
            ]
        }

        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            },
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            res_data = json.loads(resp.read().decode("utf-8"))
            content = res_data["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            ai_payee = str(parsed.get("payee") or "").strip()
            ai_chk = re.sub(r'\D', '', str(parsed.get("check_number") or "").strip()) or None
            if ai_payee and not _is_invalid_check_payee(ai_payee):
                print(f"--> [CHECK VISION FALLBACK] Read handwritten payee='{ai_payee}', check#='{ai_chk}'")
                return (ai_payee, ai_chk)
            return (None, ai_chk)
    except Exception as e:
        print(f"--> [CHECK VISION FALLBACK WARNING]: {e}")
        return (None, None)


def extract_check_images(file_path, temp_dir, use_history=True, client_history_fetcher=None, parent_name=None, client_name=None, original_filename=None):
    ext = os.path.splitext(file_path.lower())[1]
    if ext in ['.png', '.jpg', '.jpeg']:
        png_paths = [file_path]
    else:
        png_paths = convert_pdf_to_png(file_path, temp_dir)
    client = get_vision_client()

    history_rules = []
    if use_history and client_history_fetcher:
        try:
            import inspect
            sig = inspect.signature(client_history_fetcher)
            if len(sig.parameters) >= 2:
                history_rules = client_history_fetcher(client_name or "DEFAULT", parent_name)
            else:
                history_rules = client_history_fetcher(client_name or "DEFAULT")
            print(f"--> [CHECK GL MATCHING] Loaded {len(history_rules)} rules for '{client_name or 'DEFAULT'}' (Parent: '{parent_name}')")
        except Exception as e:
            print(f"--> [CHECK GL MATCHING] Error fetching history rules: {e}")

    extracted_checks = []
    filename_to_check = original_filename or os.path.basename(file_path)

    for png_path in png_paths:
        words = ocr_page_to_words(client, png_path)
        if not words:
            continue

        full_str = ' '.join(w['text'] for w in words)
        max_x = max(w['x_max'] for w in words)
        max_y = max(w['y_max'] for w in words)

        # Restrict check region if full page has header/footer statement elements
        check_region_words = [
            w for w in words if 250 <= w['center_y'] <= 750
        ] if any(w['center_y'] > 850 for w in words) else words

        check_lines = group_words_to_lines(check_region_words)

        # 1. Extract Check Number (Prioritize top header row on image, fallback to filename)
        check_number = None
        all_document_lines = group_words_to_lines(words)
        for y, line_words in all_document_lines:
            line_str = ' '.join(w['text'] for w in line_words).strip()
            line_upper = line_str.upper()
            if 'CHECK' in line_upper and ('NUMBER' in line_upper or 'NUM' in line_upper or '#' in line_upper or 'NO' in line_upper):
                nums = re.findall(r'\b\d{3,8}\b', line_str)
                if nums:
                    check_number = nums[-1]
                    break

        if not check_number and filename_to_check:
            fn_match = re.search(r'(?:CHECK|CHK)?\s*#?\s*(\d{3,8})\b', filename_to_check, re.IGNORECASE)
            if fn_match and fn_match.group(1):
                check_number = fn_match.group(1)

        if not check_number:
            header_match = re.search(r'Check\s*(?:Number|Num|#)?\s*[:#]?\s*(\d{3,8})\b', full_str, re.IGNORECASE)
            if header_match:
                check_number = header_match.group(1)

        # 2. Extract Business Name (Top-left of check scan area)
        business_name = None
        for avg_y, line_words in check_lines:
            line_text = ' '.join(w['text'] for w in line_words).strip()
            line_upper = line_text.upper()
            if line_words[0]['center_x'] < (0.55 * max_x):
                if re.search(r'\b(?:INC|LLC|CORP|HOMES|GROUP|SHOP|COMPANY|CO|SERVICES|ENTERPRISES|AUTO)\b', line_upper) or ('TOIRAK' in line_upper):
                    clean_name = re.sub(r'^\s*AN\s*:\s*\d+\s*', '', line_text, flags=re.IGNORECASE).strip()
                    if clean_name and len(clean_name) >= 3:
                        business_name = clean_name
                        break

        if business_name:
            business_name = re.sub(r'&\s*#\s*39\s*;?', "'", business_name, flags=re.IGNORECASE)
            business_name = re.sub(r"\s*'\s*", "'", business_name)
            if check_number:
                business_name = re.sub(r'\s*\b' + re.escape(check_number) + r'\b\s*$', '', business_name).strip()
            business_name = re.sub(r'\s*\b\d{4,8}\b\s*$', '', business_name).strip()

        # 3. Extract Payee ("PAY TO THE ORDER OF")
        payee = None
        for_payee = None
        for avg_y, line_words in check_lines:
            line_text = ' '.join(w['text'] for w in line_words).strip()
            if re.search(r'^\s*FOR\b', line_text, re.IGNORECASE) or re.search(r'^\s*MEMO\b', line_text, re.IGNORECASE):
                for_tokens = []
                past_for = False
                for w in line_words:
                    if w['text'].upper() in ['FOR', 'MEMO']:
                        past_for = True
                        continue
                    if past_for:
                        for_tokens.append(w['text'])
                if for_tokens:
                    for_payee = ' '.join(for_tokens).strip()

        order_y = None
        for avg_y, line_words in check_lines:
            line_text = ' '.join(w['text'] for w in line_words).strip()
            line_upper = line_text.upper()
            if 'ORDER OF' in line_upper or 'PAY TO' in line_upper or 'PAY' in line_upper:
                order_y = avg_y
                tokens = []
                past_anchor = False
                for w in line_words:
                    t_upper = w['text'].upper()
                    if t_upper in ['ORDER', 'OF', 'PAY', 'TO', 'THE']:
                        past_anchor = True
                        continue
                    if past_anchor:
                        if t_upper in ['DOLLARS', '$', '=']:
                            continue
                        if re.match(r'^\$?\d+(?:,\d{3})*(?:\.\d+)?=?$', w['text']):
                            continue
                        if re.match(r'^\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}$', w['text']):
                            continue
                        tokens.append(w['text'])
                if tokens:
                    cand_payee = ' '.join(tokens).strip()
                    if not _is_invalid_check_payee(cand_payee):
                        payee = cand_payee
                        break

        if not payee and order_y:
            for avg_y, line_words in check_lines:
                if abs(avg_y - order_y) <= 45 and avg_y != order_y:
                    line_text = ' '.join(w['text'] for w in line_words).strip()
                    line_upper = line_text.upper()
                    if not any(k in line_upper for k in ['DATE', 'DOLLARS', 'SEVENTY', 'CHECK', 'FOR', 'MEMO']):
                        t_list = []
                        for w in line_words:
                            w_up = w['text'].upper()
                            if w_up in ['TO', 'THE', 'PAY', 'ORDER', 'OF']:
                                continue
                            if w['text'] in ['$', '=', '%', '/', '.'] or re.match(r'^\$?\d+(?:,\d{3})*(?:\.\d{2})?$', w['text']):
                                continue
                            if re.match(r'^\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}$', w['text']):
                                continue
                            # Skip date/amount tokens on the far right above the payee line
                            if avg_y < order_y and w['center_x'] > (0.60 * max_x):
                                continue
                            t_list.append(w['text'])
                        if t_list:
                            cand_payee = ' '.join(t_list).strip()
                            if not _is_invalid_check_payee(cand_payee):
                                payee = cand_payee
                                break

        if not payee:
            if filename_to_check:
                fn_payee_match = re.search(r'(?:CHECK|CHK)?\s*#?\s*\d{3,8}\s*[-–_]\s*(.+?)(?:\.[a-z0-9]{3,4})?$', filename_to_check, re.IGNORECASE)
                if fn_payee_match and fn_payee_match.group(1):
                    clean_fn_payee = fn_payee_match.group(1).strip()
                    if clean_fn_payee.lower() not in ['pdf', 'png', 'jpg', 'jpeg']:
                        payee = clean_fn_payee
        if not payee:
            payee = for_payee or business_name

        # 4. Extract Amount
        amount = None
        amt_match = re.search(r'Check\s*Amount\s*\$?\s*([\d,]+(?:\.\d{2})?)', full_str, re.IGNORECASE)
        if amt_match:
            try:
                amount = float(amt_match.group(1).replace(',', ''))
            except ValueError:
                pass
        if amount is None:
            amt_match2 = re.search(r'\$\s*([\d,]+\.\d{2})', full_str)
            if amt_match2:
                try:
                    amount = float(amt_match2.group(1).replace(',', ''))
                except ValueError:
                    pass

        # 5. GL Account Matching for Check Payee & Check Number
        raw_payee_val = (payee or for_payee or "").strip()
        clean_payee_val = raw_payee_val
        if clean_payee_val:
            # Strip common trailing OCR check noise (e.g. ", 400-005", ". \"", trailing check amounts/punctuation)
            clean_payee_val = re.sub(r'[\s,.\-"\']+\d[\d,.\-\s]*$', '', clean_payee_val).strip()
            clean_payee_val = re.sub(r'[\s,.\-"\':;|]+$', '', clean_payee_val).strip()
            clean_payee_val = re.sub(r'\s+', ' ', clean_payee_val).strip()

        acct_num, acct_name, conf, matched_desc = None, None, 0.0, ""
        match_src = "Default"
        primary_desc = clean_payee_val or raw_payee_val or business_name or ""
        check_desc = f"{primary_desc} {check_number or ''}".strip()

        if primary_desc:
            acct_num, acct_name, conf, matched_desc = match_gl_account(
                raw_desc=primary_desc,
                history_rules=history_rules,
                default_deposit="260",
                default_withdrawal="500",
                is_deposit=False
            )
            if conf > 0:
                match_src = "Matched"

        if conf == 0 and check_desc and check_desc != primary_desc:
            acct_num, acct_name, conf, matched_desc = match_gl_account(
                raw_desc=check_desc,
                history_rules=history_rules,
                default_deposit="260",
                default_withdrawal="500",
                is_deposit=False
            )
            if conf > 0:
                match_src = "Matched"

        # 6. Smart Vision Fallback ONLY when OCR payee is invalid/missing or unmatched (e.g. cursive handwritten checks)
        if _is_invalid_check_payee(clean_payee_val) or (conf == 0 and (not payee or payee == business_name or payee == for_payee)):
            ai_payee, ai_chk = _vision_fallback_read_check_payee(png_path)
            if ai_chk and not check_number:
                check_number = ai_chk
            if ai_payee:
                raw_payee_val = ai_payee
                clean_payee_val = ai_payee
                ai_acct, ai_acct_name, ai_conf, ai_matched_desc = match_gl_account(
                    raw_desc=ai_payee,
                    history_rules=history_rules,
                    default_deposit="260",
                    default_withdrawal="500",
                    is_deposit=False
                )
                if ai_conf > 0:
                    acct_num, acct_name, conf, matched_desc = ai_acct, ai_acct_name, ai_conf, ai_matched_desc
                    match_src = "Matched"

        extracted_checks.append({
            'check_number': check_number,
            'payee': clean_payee_val or raw_payee_val,
            'raw_payee': raw_payee_val,
            'business_name': business_name,
            'amount': amount,
            'account': acct_num,
            'account_name': acct_name,
            'matched_description': (matched_desc or "").strip(),
            'match_confidence': conf,
            'match_source': match_src
        })

    return {
        'success': True,
        'count': len(extracted_checks),
        'checks': extracted_checks
    }

