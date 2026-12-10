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
import argparse
import platform
from bs4 import BeautifulSoup
from selenium import webdriver
from urllib.parse import urlparse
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

def startBrowser(chrome_driver_path):
    """Starts browser with predefined parameters"""
    chrome_options = Options()
    if "GOOGLE_CHROME_PATH" in os.environ:
        chrome_options.binary_location = os.getenv('GOOGLE_CHROME_PATH')
    #chrome_options.add_argument('--headless')
    chrome_service = Service(chrome_driver_path)
    driver = webdriver.Chrome(service=chrome_service, options=chrome_options)
    return driver

def listToFile(browser, baseDir):
    """Gets html from search list and saves in html file"""
    filename = '{}index.html'.format(baseDir)
    # creating directories, if needed
    path = pathlib.Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    # getting web page source
    #html = browser.page_source
    html = browser.execute_script("return document.documentElement.outerHTML")
    # saving the page
    with io.open(filename, 'w', encoding='utf-8') as f: f.write(html)

def imgToFile(outputdir, recipeID, img_url):
    img_path = '{}images/{}.jpg'.format(outputdir, recipeID)
    path = pathlib.Path(img_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    urlretrieve(img_url, img_path)
    return '../images/{}.jpg'.format(recipeID)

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

def run(webdriverfile, outputdir, separate_json, max_recipes=None):
    """Scraps all recipes and stores them in html"""
    print('[CD] Welcome to cookidump, starting things off...')
    # fixing the outputdir parameter, if needed
    if outputdir[-1:][0] != '/': outputdir += '/'
    locale = str(input('[CD] Complete the website domain: https://cookidoo.'))
    baseURL = 'https://cookidoo.{}/'.format(locale)
    brw = startBrowser(webdriverfile)
    # opening the home page
    brw.get(baseURL)
    time.sleep(PAGELOAD_TO)
    reply = input('[CD] Please login to your account and then enter y to continue: ')
    # recipes base url
    rbURL = 'https://cookidoo.{}/search/'.format(locale)
    brw.get(rbURL)
    time.sleep(PAGELOAD_TO)
    # possible filters done here
    reply = input('[CD] Set your filters, if any, and then enter y to continue: ')
    # asking for additional details for output organization
    custom_output_dir = input("[CD] enter the directory name to store the results (ex. vegeratian): ")
    if custom_output_dir : outputdir += '{}/'.format(custom_output_dir)
    # proceeding
    print('[CD] Proceeding with scraping')
    # removing the user profile (if present)
    try:
        profile = brw.find_element(By.TAG_NAME, 'core-user-profile')
        brw.execute_script("arguments[0].remove();", profile)
    except:
        pass
    # clicking on cookie accept
    try: brw.find_element(By.CLASS_NAME, 'accept-cookie-container').click()
    except: pass
    # showing all recipes: the search page loads them in batches through a "Carica altre" button
    total = _safe(lambda: int(re.sub(r'\D', '', brw.find_element(By.CSS_SELECTOR, '#button-context-recipes span').text)))
    if total: print('[CD] Ricette trovate dalla ricerca: {}'.format(total))
    target = min(total, max_recipes) if (total and max_recipes) else (max_recipes or total)

    def countTiles():
        return len([e for e in brw.find_elements(By.CLASS_NAME, 'link--alt')
                    if '/recipes/recipe/' in (e.get_attribute('href') or '')])

    previousElements = 0
    count = 0
    while True:
        currentElements = countTiles()
        print("[CD] Ricette caricate: {}{}".format(currentElements, '/{}'.format(target) if target else ''))
        if target and currentElements >= target:
            break

        if currentElements == previousElements: count += 1
        else: count = 0
        if count >= MAX_SCROLL_RETRIES:
            break
        previousElements = currentElements

        buttons = brw.find_elements(By.CSS_SELECTOR, '[data-cy="load-more-button"]')
        if buttons:
            try:
                brw.execute_script("arguments[0].scrollIntoView({block: 'center'});", buttons[0])
                brw.execute_script("arguments[0].click();", buttons[0])
            except Exception:
                pass
        else:
            brw.execute_script("window.scrollTo(0, document.body.scrollHeight);")
        time.sleep(SCROLL_TO)

    print('[CD] Scrolling terminato: {} ricette caricate'.format(currentElements))

    # saving all recipes urls
    els = brw.find_elements(By.CLASS_NAME, 'link--alt')
    recipesURLs = []
    for el in els:
        recipeURL = el.get_attribute('href')
        recipesURLs.append(recipeURL)
        recipeID = recipeURL.split('/')[-1:][0]
        brw.execute_script("arguments[0].setAttribute(arguments[1], arguments[2]);", el, 'href', './recipes/{}.html'.format(recipeID))

    # removing search bar
    try: brw.execute_script("var element = arguments[0];element.parentNode.removeChild(element);", brw.find_element(By.TAG_NAME, 'core-search-bar'))
    except: pass

    # removing scripts
    for s in brw.find_elements(By.TAG_NAME, 'script'):
        try: brw.execute_script("var element = arguments[0];element.parentNode.removeChild(element);", s)
        except: pass

    # saving the list to file
    listToFile(brw, outputdir)

    # filter recipe Url list because it contains terms-of-use, privacy, disclaimer links too
    recipesURLs = [l for l in recipesURLs if '/recipes/recipe/' in l]
    if max_recipes: recipesURLs = recipesURLs[:max_recipes]

    # getting all recipes
    print("Getting all recipes...")
    c = 0
    recipeData = []
    for recipeURL in recipesURLs:
        try:
            # building urls
            u = str(urlparse(recipeURL).path)
            if u[0] == '/': u = '.'+u
            recipeID = u.split('/')[-1:][0]
            # opening recipe url
            brw.get(recipeURL)
            time.sleep(PAGELOAD_TO)
            # removing the base href header
            try: brw.execute_script("var element = arguments[0];element.parentNode.removeChild(element);", brw.find_element(By.TAG_NAME, 'base'))
            except: pass
            # removing the name
            try:
                profile = brw.find_element(By.TAG_NAME, 'core-user-profile')
                brw.execute_script("arguments[0].remove();", profile)
            except:
                pass
            # changing the top url
            # (recipes/ sits one level below index.html, so the link is ../index.html)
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
                    # point the main recipe image to the local copy (recipes/ -> ../images/)
                    for main_img in brw.find_elements(By.CSS_SELECTOR, 'img.recipe-card__image'):
                        brw.execute_script("arguments[0].setAttribute('srcset', ''); arguments[0].setAttribute('src', arguments[1]);", main_img, local_img_path)
                except Exception as e:
                    print('[CD] Immagine non salvata per {}: {}'.format(recipeID, str(e).split('\n')[0]))
            else:
                print('[CD] Nessuna immagine trovata per {}'.format(recipeID))
            # extracting JSON info (before scripts are removed)
            recipe = recipeToJSON(brw, recipeID)
            # removing scripts so the saved page does not re-render / redirect when opened offline
            for sc in brw.find_elements(By.TAG_NAME, 'script'):
                _safe(lambda: brw.execute_script("arguments[0].parentNode.removeChild(arguments[0]);", sc))
            # saving the file
            recipeToFile(brw, '{}recipes/{}.html'.format(outputdir, recipeID))
            # saving JSON file, if needed
            if separate_json:
                print('[CD] Writing recipe to JSON file')
                with open('{}recipes/{}.json'.format(outputdir, recipeID), 'w', encoding='utf-8') as outfile: json.dump(recipe, outfile, ensure_ascii=False)
            else:
                recipeData.append(recipe)
            # printing information
            c += 1
            if c % 10 == 0: print('Dumped recipes: {}/{}'.format(c, len(recipesURLs)))
        except Exception as e:
            print('[CD] Errore su {}: {}'.format(recipeURL, str(e).split('\n')[0]))
        # pause before the next recipe page (also after an error)
        time.sleep(DOWNLOAD_DELAY)

    # save JSON file, if needed
    if not separate_json:
        print('[CD] Writing recipes to JSON file')
        with open('{}data.json'.format(outputdir), 'w', encoding='utf-8') as outfile: json.dump(recipeData, outfile, ensure_ascii=False)

    # logging out
    logoutURL = 'https://cookidoo.{}/profile/logout'.format(locale)
    brw.get(logoutURL)
    time.sleep(PAGELOAD_TO)

    # closing session
    print('[CD] Closing session\n[CD] Goodbye!')
    brw.close()

if  __name__ =='__main__':
    parser = argparse.ArgumentParser(description='Dump Cookidoo recipes from a valid account')
    parser.add_argument('webdriverfile', type=str, help='the path to the Chrome WebDriver file')
    parser.add_argument('outputdir', type=str, help='the output directory')
    parser.add_argument('-s', '--separate-json', action='store_true', help='Create a separate JSON file for each recipe; otherwise, a single data file will be generated')
    parser.add_argument('-m', '--max', type=int, default=None, help='Download at most this many recipes (useful for tests)')
    args = parser.parse_args()
    run(args.webdriverfile, args.outputdir, args.separate_json, args.max)
