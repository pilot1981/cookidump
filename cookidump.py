#!/usr/bin/python3

# cookidump
# Original GitHub project:
# https://github.com/auino/cookidump

import os
import io
import re
import time
import json
import pathlib
import unicodedata
import argparse
import platform
from bs4 import BeautifulSoup
from selenium import webdriver
from html import escape
from urllib.parse import urlparse, urlunparse, parse_qs, urlencode
from urllib.request import urlretrieve
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.action_chains import ActionChains

PAGELOAD_TO = 3
SCROLL_TO = 1
DOWNLOAD_DELAY = 3  # extra seconds of pause between one recipe page and the next (to avoid account blocks)
MAX_SCROLL_RETRIES = 5
SEARCH_LIMIT = 1000        # Cookidoo shows at most 1000 results for a single search
MAX_CONSECUTIVE_ERRORS = 5 # stop if this many recipes in a row fail (expired session / block)
MAX_RESTARTS = 20          # how many times the browser may be restarted automatically after a crash
PROFILE_DIR = 'chrome_profile_cookidump'  # separate Chrome profile: keeps the login across browser restarts

def startBrowser(chrome_driver_path, profile_dir=None):
    """Starts browser with predefined parameters"""
    chrome_options = Options()
    if "GOOGLE_CHROME_PATH" in os.environ:
        chrome_options.binary_location = os.getenv('GOOGLE_CHROME_PATH')
    if profile_dir:
        chrome_options.add_argument('--user-data-dir={}'.format(os.path.abspath(profile_dir)))
    #chrome_options.add_argument('--headless')
    chrome_service = Service(chrome_driver_path)
    driver = webdriver.Chrome(service=chrome_service, options=chrome_options)
    driver.set_page_load_timeout(90)
    return driver

def keepAwake(on):
    """On Windows, stops the PC from going to sleep while the script is running"""
    if platform.system() == 'Windows':
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
        except Exception:
            pass

SESSION_ERRORS = ('invalid session id', 'read timed out', 'no such window', 'chrome not reachable',
                  'disconnected', 'target window already closed', 'session deleted', 'max retries exceeded',
                  'connection refused', 'timed out receiving', 'tab crashed', 'unable to receive message')

def isSessionError(e):
    """True if the error means the browser died or hung (not a problem of one single recipe)"""
    msg = str(e).lower()
    return any(k in msg for k in SESSION_ERRORS)

def isLoggedIn(brw):
    return bool(_safe(lambda: brw.execute_script(
        "var e = document.querySelector('.page-header__home.authenticated-only'); return !!(e && e.offsetParent !== null);"), False))

def restartBrowser(old, webdriverfile, locale):
    """Closes the dead browser and opens a new one (same profile, so the login is usually kept)"""
    _safe(lambda: old.quit())
    time.sleep(5)
    brw = startBrowser(webdriverfile, PROFILE_DIR)
    brw.get('https://cookidoo.{}/'.format(locale))
    time.sleep(PAGELOAD_TO + 2)
    _safe(lambda: brw.find_element(By.CLASS_NAME, 'accept-cookie-container').click())
    if not isLoggedIn(brw):
        input('[CD] Il browser e\' stato riavviato. Fai il login nella nuova finestra e premi INVIO per continuare: ')
    return brw

def imgToFile(outputdir, recipeID, img_url):
    img_path = '{}images/{}.jpg'.format(outputdir, recipeID)
    path = pathlib.Path(img_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    last = None
    for attempt in range(3):
        try:
            urlretrieve(img_url, img_path)
            return '../images/{}.jpg'.format(recipeID)
        except Exception as e:
            last = e
            _safe(lambda: path.unlink())
            time.sleep(2)
    raise last

def recipeToFile(browser, filename):
    """Gets html of the recipe and saves in html file"""
    # creating directories, if needed
    path = pathlib.Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    # getting web page source
    html = browser.page_source
    # saving the page
    with io.open(filename, 'w', encoding='utf-8') as f: f.write(html)

def _safe(fn, default=None):
    """Runs fn(); returns default if the page structure does not match"""
    try:
        return fn()
    except Exception:
        return default

def _txt(el):
    """Visible text of an element, with whitespace collapsed"""
    return re.sub(r'\s+', ' ', el.get_text(' ')).strip()

def _fix_punct(t):
    """Removes the spaces that get_text(' ') leaves before punctuation"""
    return re.sub(r'\s+([.,;:!?)])', r'\1', t).replace('( ', '(')

def recipeToJSON(browser, recipeID):
    html = browser.page_source
    soup = BeautifulSoup(html, 'html.parser')

    recipe = {}
    recipe['id'] = recipeID
    recipe['language'] = _safe(lambda: soup.select_one('html').attrs['lang'])
    recipe['title'] = _safe(lambda: _txt(soup.select_one('h1.recipe-card__name')))
    recipe['rating_count'] = _safe(lambda: re.sub(r'\D', '', soup.select_one('.core-rating__label').text))
    recipe['rating_score'] = _safe(lambda: soup.select_one('.core-rating__counter').text.strip())

    # prep time / total time / servings
    params = _safe(lambda: [_txt(x) for x in soup.select('.recipe-card__cook-param')], [])
    recipe['cook_params'] = params
    for item in params:
        low = item.lower()
        if low.startswith('prep'): recipe['prep_time'] = item
        elif low.startswith('totale') or low.startswith('total'): recipe['total_time'] = item
        else: recipe['servings'] = item

    recipe['difficulty'] = _safe(lambda: _txt(soup.select_one('rdp-difficulty p')))
    recipe['tm-versions'] = _safe(lambda: [_txt(d).lower() for d in soup.select('#devices-and-accessories-section .recipe-device__name')], [])

    def _ingredient(li):
        name = _safe(lambda: _txt(li.select_one('.recipe-ingredient__name')), '')
        desc = _safe(lambda: _txt(li.select_one('.recipe-ingredient__description')), '')
        return (name + (', ' + desc if desc else '')).strip() or _txt(li)
    recipe['ingredients'] = _safe(lambda: [_ingredient(li) for li in soup.select('#ingredients-section li')], [])

    recipe['nutritions'] = _safe(lambda: {
        _txt(i.select_one('.rdp-nutritious__name')).lower(): _txt(i.select_one('.rdp-nutritious__value'))
        for i in soup.select('rdp-nutritious .rdp-nutritious__item')}, {})

    recipe['steps'] = _safe(lambda: [_fix_punct(_txt(li)) for li in soup.select('#preparation-steps-section li')], [])
    recipe['tags'] = _safe(lambda: [_txt(a).lower() for a in soup.select('.core-tags-wrapper__tags-container a')], [])

    return recipe

CATEGORY_RE = re.compile(r'VrkNavCategory-[A-Za-z]+-\d+')

def setQueryParam(url, **params):
    """Returns url with the given query parameters replaced (None removes them)"""
    parts = urlparse(url)
    q = parse_qs(parts.query, keep_blank_values=True)
    for k, v in params.items():
        if v is None: q.pop(k, None)
        else: q[k] = v if isinstance(v, list) else [v]
    return urlunparse(parts._replace(query=urlencode(q, doseq=True, safe=',')))

def readTotal(brw, wait=12):
    """Number of results shown by the search page (waits for it to appear)"""
    end = time.time() + wait
    while time.time() < end:
        val = _safe(lambda: int(re.sub(r'\D', '', brw.find_element(By.CSS_SELECTOR, '#button-context-recipes span').text)))
        if val is not None: return val
        time.sleep(1)
    return None

def collectRecipeURLs(brw):
    """All recipe links currently present in the search page (one browser call)"""
    return brw.execute_script(
        "return Array.from(document.querySelectorAll('.link--alt')).map(a => a.href).filter(h => h.includes('/recipes/recipe/'));")

def loadAllTiles(brw, target):
    """Clicks 'Carica altre' until `target` recipes are loaded (or nothing new appears)"""
    previous, count = 0, 0
    while True:
        current = len(collectRecipeURLs(brw))
        print('[CD]   ricette caricate: {}/{}'.format(current, target))
        if current >= target: break
        count = count + 1 if current == previous else 0
        if count >= MAX_SCROLL_RETRIES: break
        previous = current
        buttons = brw.find_elements(By.CSS_SELECTOR, '[data-cy="load-more-button"]')
        if buttons:
            _safe(lambda: brw.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", buttons[0]))
        else:
            brw.execute_script("window.scrollTo(0, document.body.scrollHeight);")
        time.sleep(SCROLL_TO)
    return collectRecipeURLs(brw)

def discoverCategories(brw):
    """Finds the category ids of the search page (reads them from the page, opening the Category filter)"""
    ids = set(CATEGORY_RE.findall(brw.page_source))
    try:
        btn = brw.find_element(By.CSS_SELECTOR, '[data-cy="button-open-filter-group"][data-cy-group="category"]')
        brw.execute_script("arguments[0].click();", btn)
        time.sleep(2)
        ids |= set(CATEGORY_RE.findall(brw.page_source))
    except Exception:
        pass
    if ids:
        return sorted(ids)
    print('[CD] Categorie non trovate nella pagina: provo gli id standard VrkNavCategory-RPF-001..030')
    return ['VrkNavCategory-RPF-{:03d}'.format(i) for i in range(1, 31)]

def _norm(t):
    """Lowercase, accent-free version of a title (to check alphabetical order)"""
    return ''.join(c for c in unicodedata.normalize('NFD', t.lower()) if unicodedata.category(c) != 'Mn')

def tileTitles(brw, n=60):
    """Titles of the first n recipe tiles in the page"""
    return brw.execute_script(
        "return Array.from(document.querySelectorAll('core-tile .core-tile__description-text')).map(e => e.textContent.trim()).filter(Boolean).slice(0, arguments[0]);", n)

def looksAlphabetical(titles):
    """True if the titles are (mostly) in alphabetical order"""
    t = [_norm(x) for x in titles]
    if len(t) < 10: return False
    ok = sum(1 for a, b in zip(t, t[1:]) if a <= b)
    return ok / (len(t) - 1) >= 0.85

def discoverSort(brw, url, forced_param=None):
    """Finds out how the sort order is written in the search URL.
    A single search shows only 1000 results, but every sort order shows a different 1000:
    the union of several orders can cover bigger categories. Returns (param_name, [sort values])"""
    values = _safe(lambda: brw.execute_script(
        "return Array.from(document.querySelectorAll('input[name=sort-by]')).map(i => i.value);"), []) or []
    values = [v for v in values if v and v != 'relevance']
    param = forced_param
    if not param and values:
        probe = 'title' if 'title' in values else values[0]
        before = parse_qs(urlparse(brw.current_url).query)
        try:
            brw.execute_script("var r = document.querySelector('input[name=sort-by][value=' + arguments[0] + ']'); r.click();", probe)
            time.sleep(3)
            after = parse_qs(urlparse(brw.current_url).query)
            for k, v in after.items():
                if before.get(k) != v and probe in v:
                    param = k
                    break
        except Exception:
            pass
    if param and 'title' in values:
        # check that the parameter really sorts the results
        brw.get(setQueryParam(url, **{param: 'title', 'page': None}))
        time.sleep(PAGELOAD_TO)
        if not looksAlphabetical(_safe(lambda: tileTitles(brw), [])):
            print('[CD] Il parametro di ordinamento "{}" non sembra funzionare'.format(param))
            param = None
    if param:
        print('[CD] Ordinamento rilevato: ?{}=...  valori: {}'.format(param, ', '.join(values)))
    else:
        print('[CD] Non riesco a capire come funziona l\'ordinamento: le categorie sopra le {} ricette resteranno incomplete'.format(SEARCH_LIMIT))
    return param, values

def completeWithSorts(brw, url, urls, total, sort):
    """Adds the recipes that a single search cannot reach, repeating it with other sort orders"""
    param, values = sort
    found = list(dict.fromkeys(urls))
    if not param: return found
    for v in values:
        if len(found) >= total: break
        print('[CD]   ordinamento "{}": ho {}/{} ricette, cerco le mancanti'.format(v, len(found), total))
        brw.get(setQueryParam(url, **{param: v, 'page': None}))
        time.sleep(PAGELOAD_TO)
        more = loadAllTiles(brw, min(total, SEARCH_LIMIT))
        known = set(found)
        found += [u for u in dict.fromkeys(more) if u not in known]
    return found

FILTER_SEL = "input[type=checkbox], input[type=radio], [role=checkbox], [role=radio], [role=option], [role=switch]"
FILTER_ROOT = "(document.querySelector('[data-cy=core-modal-container]') || document.querySelector('[role=dialog]') || document)"

def discoverFilterOptions(brw, url, group, max_options=40):
    """Opens a filter group (e.g. 'portions', 'time') of the search page, clicks each option and reads
    how it appears in the URL. Returns [(label, {param: value, ...}), ...]"""
    LIST_JS = """
        var root = %s;
        return Array.from(root.querySelectorAll('%s')).filter(function(e) { return e.name !== 'sort-by'; }).map(function(el) {
            var lab = el.closest('label') || (el.id ? document.querySelector('label[for="' + el.id + '"]') : null);
            var t = lab ? lab.textContent : (el.textContent || el.getAttribute('aria-label') || el.value || '');
            return t.replace(/\\s+/g, ' ').trim();
        });""" % (FILTER_ROOT, FILTER_SEL)
    CLICK_JS = """
        var els = Array.from(%s.querySelectorAll('%s')).filter(function(e) { return e.name !== 'sort-by'; });
        if (els[arguments[0]]) els[arguments[0]].click();""" % (FILTER_ROOT, FILTER_SEL)
    APPLY_JS = """
        var b = Array.from(%s.querySelectorAll('button')).find(function(x) {
            return /applica|mostra|risultat|conferma|filtra|salva/i.test(x.textContent || '');
        });
        if (b) { b.click(); return true; } return false;""" % FILTER_ROOT
    HTML_JS = "return %s.outerHTML;" % FILTER_ROOT

    def openGroup(native=False):
        """Opens the filter window and waits for its options to appear (they load after the window opens)"""
        brw.get(url)
        time.sleep(PAGELOAD_TO)
        btn = brw.find_element(By.CSS_SELECTOR, '[data-cy="button-open-filter-group"][data-cy-group="{}"]'.format(group))
        if native:
            brw.execute_script("arguments[0].scrollIntoView({block: 'center'});", btn)
            time.sleep(1)
            btn.click()
        else:
            brw.execute_script("arguments[0].click();", btn)
        end = time.time() + 15
        found = []
        while time.time() < end:
            found = brw.execute_script(LIST_JS) or []
            if found: break
            time.sleep(1)
        return found

    native = False
    labels = openGroup()
    if not labels:
        native = True
        labels = openGroup(native=True)   # second try with a real click
    base_url = brw.current_url
    base = parse_qs(urlparse(base_url).query)
    labels = labels[:max_options]
    print('[CD]   filtro "{}": trovati {} elementi selezionabili nella finestra'.format(group, len(labels)))
    if not labels:
        # nothing recognised: save the HTML of the window so that the selectors can be fixed
        fname = 'debug_filtro_{}.html'.format(group)
        with io.open(fname, 'w', encoding='utf-8') as f:
            f.write(_safe(lambda: brw.execute_script(HTML_JS), '') or brw.page_source)
        print('[CD]   non riconosco le opzioni: ho salvato la finestra in {}'.format(os.path.abspath(fname)))
        return []
    options = []
    for idx, label in enumerate(labels):
        try:
            if idx > 0: openGroup(native)
            brw.execute_script(CLICK_JS, idx)
            time.sleep(2)
            if brw.current_url == base_url:
                brw.execute_script(APPLY_JS)
                time.sleep(3)
            after = parse_qs(urlparse(brw.current_url).query)
            diff = {k: v for k, v in after.items() if base.get(k) != v and k not in ('page', 'sortby')}
            if diff:
                options.append((label or str(idx), diff))
            elif idx < 3:
                print('[CD]   filtro "{}": cliccando "{}" l\'URL non cambia'.format(group, label))
        except Exception as e:
            if isSessionError(e): raise
    return options

def fetchCategory(brw, cat, url, sort_info, sort_param):
    """Opens one search and returns (declared total, recipe urls, sort_info)"""
    if cat:
        brw.get(url)
        time.sleep(PAGELOAD_TO)
    total = readTotal(brw)
    if not total:
        return None, [], sort_info
    label = cat or 'ricerca'
    print('[CD] {}: {} ricette trovate{}'.format(label, total, ' (una ricerca ne mostra solo {}: uso piu\' ordinamenti)'.format(SEARCH_LIMIT) if total > SEARCH_LIMIT else ''))
    urls = loadAllTiles(brw, min(total, SEARCH_LIMIT))
    if total > SEARCH_LIMIT:
        if sort_info is None:
            sort_info = discoverSort(brw, url, sort_param)
        urls = completeWithSorts(brw, url, urls, total, sort_info)
    return total, urls, sort_info

def downloadRecipe(brw, recipeURL, outputdir):
    """Opens a recipe page, saves html + image + json, returns the recipe dict"""
    recipeID = urlparse(recipeURL).path.rstrip('/').split('/')[-1]
    brw.get(recipeURL)
    time.sleep(PAGELOAD_TO)
    if 'login' in brw.current_url.lower():
        raise RuntimeError('sessione scaduta: effettua di nuovo il login')
    # removing the base href header
    _safe(lambda: brw.execute_script("var element = arguments[0];element.parentNode.removeChild(element);", brw.find_element(By.TAG_NAME, 'base')))
    # removing the name
    _safe(lambda: brw.execute_script("arguments[0].remove();", brw.find_element(By.TAG_NAME, 'core-user-profile')))
    # changing the top url (recipes/ sits one level below index.html, so the link is ../index.html)
    for home in brw.find_elements(By.CLASS_NAME, 'page-header__home'):
        _safe(lambda: brw.execute_script("arguments[0].setAttribute(arguments[1], arguments[2]);", home, 'href', '../index.html'))
    # saving recipe image (optional: a missing image must not discard the recipe)
    img_url = None
    for sel in ('img.recipe-card__image', '.recipe-card__image-wrapper img', 'meta[property="og:image"]'):
        try:
            el = brw.find_element(By.CSS_SELECTOR, sel)
            img_url = el.get_attribute('content') if sel.startswith('meta') else el.get_attribute('src')
            if img_url: break
        except Exception:
            continue
    if img_url:
        try:
            local_img_path = imgToFile(outputdir, recipeID, img_url)
            for main_img in brw.find_elements(By.CSS_SELECTOR, 'img.recipe-card__image'):
                brw.execute_script("arguments[0].setAttribute('srcset', ''); arguments[0].setAttribute('src', arguments[1]);", main_img, local_img_path)
        except Exception as e:
            raise RuntimeError('immagine non scaricata ({}): la ricetta verra\' riprovata al prossimo avvio'.format(str(e).split('\n')[0]))
    # extracting JSON info (before scripts are removed)
    recipe = recipeToJSON(brw, recipeID)
    if not img_url:
        recipe['no_image'] = True
    # removing scripts so the saved page does not re-render / redirect when opened offline
    for sc in brw.find_elements(By.TAG_NAME, 'script'):
        _safe(lambda: brw.execute_script("arguments[0].parentNode.removeChild(arguments[0]);", sc))
    # saving the html first, the json last: the json marks the recipe as completed (used to resume)
    recipeToFile(brw, '{}recipes/{}.html'.format(outputdir, recipeID))
    with open('{}recipes/{}.json'.format(outputdir, recipeID), 'w', encoding='utf-8') as outfile:
        json.dump(recipe, outfile, ensure_ascii=False)
    return recipe

def isDone(outputdir, recipeID):
    """A recipe is complete when its html and json exist and so does its image (or it has none)"""
    j = '{}recipes/{}.json'.format(outputdir, recipeID)
    if not (os.path.exists(j) and os.path.exists('{}recipes/{}.html'.format(outputdir, recipeID))):
        return False
    if os.path.exists('{}images/{}.jpg'.format(outputdir, recipeID)):
        return True
    return bool(_safe(lambda: json.load(open(j, encoding='utf-8')).get('no_image'), False))

def loadSavedRecipes(outputdir):
    """Reads back all the recipe json files already saved"""
    recipes = []
    for f in sorted(pathlib.Path('{}recipes'.format(outputdir)).glob('*.json')):
        try:
            recipes.append(json.loads(f.read_text(encoding='utf-8')))
        except Exception:
            pass
    return recipes

def buildIndex(outputdir, recipes):
    """Writes index.html: a searchable list of every recipe saved so far"""
    rows = []
    for r in sorted(recipes, key=lambda x: (x.get('title') or '').lower()):
        rid = r['id']
        has_img = pathlib.Path('{}images/{}.jpg'.format(outputdir, rid)).exists()
        meta = ' · '.join(x for x in (r.get('total_time'), r.get('servings'), r.get('difficulty')) if x)
        rows.append('<li data-t="{t}"><a href="recipes/{i}.html">{img}<span><b>{title}</b><small>{meta}</small></span></a></li>'.format(
            t=escape((r.get('title') or '').lower()), i=escape(rid),
            img='<img loading="lazy" src="images/{}.jpg" alt="">'.format(escape(rid)) if has_img else '<i></i>',
            title=escape(r.get('title') or rid), meta=escape(meta)))
    page = """<!DOCTYPE html><html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ricette Cookidoo ({n})</title>
<style>body{{font-family:system-ui,sans-serif;max-width:900px;margin:0 auto;padding:1rem}}
input{{width:100%;padding:.7rem;font-size:1rem;margin:.5rem 0 1rem;box-sizing:border-box}}
ul{{list-style:none;padding:0;margin:0}}li a{{display:flex;gap:.8rem;align-items:center;padding:.4rem;border-bottom:1px solid #8884;color:inherit;text-decoration:none}}
li img,li i{{width:64px;height:64px;object-fit:cover;border-radius:6px;flex:none;background:#8883}}
li span{{display:flex;flex-direction:column}}small{{opacity:.7}}</style></head><body>
<h1>Ricette Cookidoo ({n})</h1><input id="q" type="search" placeholder="Cerca una ricetta..."><ul id="l">{rows}</ul>
<script>document.getElementById('q').addEventListener('input',function(e){{var v=e.target.value.toLowerCase();document.querySelectorAll('#l li').forEach(function(li){{li.style.display=li.dataset.t.indexOf(v)>-1?'':'none'}})}})</script>
</body></html>""".format(n=len(rows), rows='\n'.join(rows))
    with io.open('{}index.html'.format(outputdir), 'w', encoding='utf-8') as f: f.write(page)

def run(webdriverfile, outputdir, separate_json, max_recipes=None, single=False, sort_param=None, general_only=False, filters_only=False):
    """Scraps all recipes and stores them in html"""
    print('[CD] Welcome to cookidump, starting things off...')
    # fixing the outputdir parameter, if needed
    if outputdir[-1:][0] != '/': outputdir += '/'
    locale = str(input('[CD] Complete the website domain: https://cookidoo.'))
    baseURL = 'https://cookidoo.{}/'.format(locale)
    brw = startBrowser(webdriverfile, PROFILE_DIR)
    # opening the home page
    brw.get(baseURL)
    time.sleep(PAGELOAD_TO)
    if isLoggedIn(brw):
        print('[CD] Login gia\' attivo (profilo del browser salvato)')
    reply = input('[CD] Please login to your account and then enter y to continue: ')
    # recipes base url
    rbURL = 'https://cookidoo.{}/search/'.format(locale)
    brw.get(rbURL)
    time.sleep(PAGELOAD_TO)
    # possible filters done here
    reply = input('[CD] Set your filters, if any, and then enter y to continue: ')
    searchURL = brw.current_url
    # asking for additional details for output organization
    custom_output_dir = input("[CD] enter the directory name to store the results (ex. vegeratian): ")
    if custom_output_dir : outputdir += '{}/'.format(custom_output_dir)
    pathlib.Path(outputdir).mkdir(parents=True, exist_ok=True)
    print('[CD] Cartella di output: {}'.format(os.path.abspath(outputdir)))
    print('[CD] Proceeding with scraping')
    keepAwake(True)
    # cookie banner
    _safe(lambda: brw.find_element(By.CLASS_NAME, 'accept-cookie-container').click())

    # one search per category: a single search shows at most 1000 results
    user_categories = parse_qs(urlparse(searchURL).query).get('categories')
    if general_only or filters_only:
        searches = []
        print('[CD] Salto le categorie: solo ricerca generale')
    elif single or user_categories:
        searches = [(None, searchURL)]
        print('[CD] Ricerca unica (limite di {} risultati)'.format(SEARCH_LIMIT))
    else:
        cats = discoverCategories(brw)
        print('[CD] Categorie da scaricare: {}'.format(len(cats)))
        searches = [(c, setQueryParam(searchURL, categories=c, page=None)) for c in cats]

    seen = set()
    st = {'done': 0, 'skipped': 0, 'errors': 0, 'restarts': 0, 'consec': 0, 'stop': False}
    incomplete = []
    sort_info = None

    def restart(e):
        """Restarts the browser after a crash; returns False if it is not possible"""
        nonlocal brw
        st['restarts'] += 1
        print('[CD] Il browser non risponde ({}): lo riavvio (riavvio {}/{})'.format(str(e).split('\n')[0][:80], st['restarts'], MAX_RESTARTS))
        try:
            brw = restartBrowser(brw, webdriverfile, locale)
            return True
        except Exception as e2:
            print('[CD] Impossibile riavviare il browser: {}'.format(str(e2).split('\n')[0]))
            st['stop'] = True
            return False

    def listSearch(label, cat, url):
        """Lists the recipes of one search; returns (total, urls) or None"""
        nonlocal sort_info
        for attempt in (1, 2):
            try:
                total, urls, sort_info = fetchCategory(brw, cat, url, sort_info, sort_param)
                return total, urls
            except Exception as e:
                if attempt == 1 and isSessionError(e) and st['restarts'] < MAX_RESTARTS and restart(e):
                    continue
                print('[CD] Errore nella ricerca {}: {}'.format(label, str(e).split('\n')[0]))
                return None

    def processRecipes(new):
        """Downloads the recipes that are not saved yet"""
        for recipeURL in new:
            if max_recipes and (st['done'] + st['skipped']) >= max_recipes:
                st['stop'] = True; break
            recipeID = urlparse(recipeURL).path.rstrip('/').split('/')[-1]
            if isDone(outputdir, recipeID):
                st['skipped'] += 1
                continue
            for attempt in (1, 2):
                try:
                    downloadRecipe(brw, recipeURL, outputdir)
                    st['done'] += 1
                    st['consec'] = 0
                    if st['done'] % 10 == 0: print('[CD] Scaricate {} ricette (gia\' presenti: {}, errori: {}, riavvii: {})'.format(st['done'], st['skipped'], st['errors'], st['restarts']))
                    break
                except Exception as e:
                    if attempt == 1 and isSessionError(e) and st['restarts'] < MAX_RESTARTS:
                        if restart(e): continue  # retry the same recipe with the new browser
                        break
                    st['errors'] += 1
                    st['consec'] += 1
                    print('[CD] Errore su {}: {}'.format(recipeURL, str(e).split('\n')[0]))
                    break
            if st['consec'] >= MAX_CONSECUTIVE_ERRORS:
                print('[CD] {} errori di fila: mi fermo per sicurezza (sessione scaduta o blocco?)'.format(st['consec']))
                st['stop'] = True
            if st['stop']: break
            # pause before the next recipe page (also after an error)
            time.sleep(DOWNLOAD_DELAY)

    declared_total = None
    try:
        # 1) one search per category
        for cat, url in searches:
            if st['stop']: break
            label = cat or 'ricerca'
            res = listSearch(label, cat, url)
            if not res: continue
            total, urls = res
            if not total:
                print('[CD] {}: nessun risultato, salto'.format(label))
                continue
            if total > SEARCH_LIMIT and len(urls) < total:
                incomplete.append((label, total, len(urls)))
            new = [u for u in urls if u not in seen]
            seen.update(new)
            print('[CD] {}: {} ricette nuove (le altre sono gia\' comparse in altre categorie)'.format(label, len(new)))
            processRecipes(new)
            # the saved ones are always usable: refresh the index after every category
            buildIndex(outputdir, loadSavedRecipes(outputdir))

        generalURL = setQueryParam(searchURL, categories=None, page=None)
        full_run = not st['stop'] and not (single or user_categories) and not max_recipes

        # 2) general search without category: finds the recipes that belong to no category
        #    (and the ones that single category searches could not reach)
        if full_run and not filters_only:
            print('[CD] Ricerca generale (senza categoria) con tutti gli ordinamenti, per le ricette rimaste fuori')
            res = listSearch('ricerca generale', 'ricerca generale', generalURL)
            if res:
                declared_total, urls = res
                new = [u for u in urls if u not in seen and not isDone(outputdir, urlparse(u).path.rstrip('/').split('/')[-1])]
                seen.update(new)
                print('[CD] Ricerca generale: {} ricette non ancora salvate'.format(len(new)))
                processRecipes(new)

        # 3) if recipes are still missing: split the general search by filters (portions, time, ...)
        if full_run:
            def countSaved():
                return len(list(pathlib.Path('{}recipes'.format(outputdir)).glob('*.json')))
            if filters_only:
                _safe(lambda: brw.get(generalURL)); time.sleep(PAGELOAD_TO)
                declared_total = readTotal(brw)
            if declared_total and countSaved() < declared_total:
                print('[CD] Mancano ancora {} ricette: suddivido la ricerca con i filtri'.format(declared_total - countSaved()))
                for group in ('portions', 'time', 'additional'):
                    if st['stop'] or countSaved() >= declared_total: break
                    options = None
                    for attempt in (1, 2):
                        try:
                            options = discoverFilterOptions(brw, generalURL, group)
                            break
                        except Exception as e:
                            if attempt == 1 and isSessionError(e) and st['restarts'] < MAX_RESTARTS and restart(e): continue
                            print('[CD] Filtro "{}": non riesco a leggerlo ({})'.format(group, str(e).split('\n')[0][:80]))
                            break
                    if not options:
                        print('[CD] Filtro "{}": nessuna opzione utilizzabile, salto'.format(group))
                        continue
                    print('[CD] Filtro "{}": {} opzioni ({})'.format(group, len(options), ', '.join(l for l, _ in options)))
                    for label, params in options:
                        if st['stop'] or countSaved() >= declared_total: break
                        name = '{}: {}'.format(group, label)
                        res = listSearch(name, name, setQueryParam(generalURL, **params))
                        if not res or not res[0]: continue
                        new = [u for u in res[1] if u not in seen and not isDone(outputdir, urlparse(u).path.rstrip('/').split('/')[-1])]
                        seen.update(new)
                        print('[CD] {}: {} ricette non ancora salvate'.format(name, len(new)))
                        processRecipes(new)
    except KeyboardInterrupt:
        print('\n[CD] Interrotto: salvo quello che c\'e\' gia\'...')
    except Exception as e:
        print('\n[CD] Errore imprevisto: {}'.format(str(e).split('\n')[0]))
    finally:
        keepAwake(False)
        recipes = loadSavedRecipes(outputdir)
        buildIndex(outputdir, recipes)
        if not separate_json:
            with open('{}data.json'.format(outputdir), 'w', encoding='utf-8') as outfile:
                json.dump(recipes, outfile, ensure_ascii=False)
        print('[CD] Ricette salvate in totale: {} (nuove: {}, gia\' presenti: {}, errori: {}, riavvii del browser: {})'.format(len(recipes), st['done'], st['skipped'], st['errors'], st['restarts']))
        if declared_total:
            print('[CD] Ricette dichiarate dalla ricerca generale: {} -> mancanti: {}'.format(declared_total, max(0, declared_total - len(recipes))))
        if incomplete:
            print('[CD] Categorie che una ricerca per categoria non riesce a completare (ricette raggiunte / dichiarate):')
            for label, total, got in incomplete:
                print('[CD]    {}: {}/{}'.format(label, got, total))
        if st['stop'] and not max_recipes:
            print('[CD] Per riprendere rilancia lo script con la stessa cartella: le ricette gia\' scaricate vengono saltate.')

    # logging out (the profile is kept, so a later run may still be logged in: leave it to the user)
    # closing session
    print('[CD] Closing session\n[CD] Goodbye!')
    _safe(lambda: brw.quit())

if  __name__ =='__main__':
    parser = argparse.ArgumentParser(description='Dump Cookidoo recipes from a valid account')
    parser.add_argument('webdriverfile', type=str, help='the path to the Chrome WebDriver file')
    parser.add_argument('outputdir', type=str, help='the output directory')
    parser.add_argument('-s', '--separate-json', action='store_true', help='Do not create the single data.json file (each recipe always has its own json in recipes/)')
    parser.add_argument('-m', '--max', type=int, default=None, help='Download at most this many recipes (useful for tests)')
    parser.add_argument('--sort-param', type=str, default=None, help='Name of the sort parameter in the search URL (normally detected automatically)')
    parser.add_argument('--general-only', action='store_true', help='Skip the category searches and only run the final general search (to find the recipes still missing)')
    parser.add_argument('--filters-only', action='store_true', help='Only run the last step: split the general search by filters (portions, time) to find the recipes still missing')
    parser.add_argument('--single', action='store_true', help='Use only the search you set up (max 1000 results) instead of splitting by category')
    args = parser.parse_args()
    run(args.webdriverfile, args.outputdir, args.separate_json, args.max, args.single, args.sort_param, args.general_only, args.filters_only)
