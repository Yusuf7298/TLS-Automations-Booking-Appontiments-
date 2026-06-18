"""
inspect_page.py
Standalone interactive DOM inspector utility.

Allows you to manually navigate to any page, clear Cloudflare checks, and then
dump the current URL, Title, HTML, screenshot, and all forms/buttons/links
to the local directory for analysis.
"""

import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

def run() -> None:
    print("=== TLS Contact DOM Inspector ===")
    url = input("Enter URL to inspect (or press Enter for default TLS login): ").strip()
    if not url:
        url = "https://visas-fr.tlscontact.com/"
    
    with sync_playwright() as p:
        browser = p.firefox.launch(headless=False)
        context = browser.new_context(viewport={"width": 1366, "height": 900})
        page = context.new_page()
        
        print(f"\nNavigating to {url} ...")
        page.goto(url)
        
        print("\n" + "="*50)
        print("BROWSER IS OPEN.")
        print("Please manually navigate, log in, or solve Cloudflare verifications.")
        print("When you are exactly on the page you want to inspect, come back here and press ENTER.")
        print("="*50 + "\n")
        
        input("Press ENTER to dump DOM... ")
        
        print("\nDumping data...")
        # Dump URL, Title
        print(f"\n[URL] {page.url}")
        print(f"[Title] {page.title()}")
        
        # Dump HTML
        html = page.content()
        Path("inspect_dump.html").write_text(html, encoding="utf-8")
        print("[HTML] Saved to inspect_dump.html")
        
        # Screenshot
        page.screenshot(path="inspect_screenshot.png")
        print("[Screenshot] Saved to inspect_screenshot.png")
        
        # Buttons, Links, Forms
        buttons = page.locator("button").evaluate_all(
            "els => els.map(e => ({text: e.innerText, id: e.id, class: e.className}))"
        )
        links = page.locator("a").evaluate_all(
            "els => els.map(e => ({text: e.innerText, href: e.href, id: e.id, class: e.className}))"
        )
        forms = page.locator("form").evaluate_all(
            "els => els.map(e => ({id: e.id, class: e.className, action: e.action}))"
        )
        
        print("\n--- ELEMENTS FOUND ---")
        print(f"Buttons ({len(buttons)}):")
        for i, b in enumerate(buttons):
            text = b.get('text', '').replace('\n', ' ').strip()[:50]
            print(f"  {i+1}. '{text}' | class='{b.get('class', '')}' | id='{b.get('id', '')}'")
            
        print(f"\nLinks ({len(links)}):")
        for i, l in enumerate(links[:20]): # Show first 20 to avoid spam
            text = l.get('text', '').replace('\n', ' ').strip()[:50]
            print(f"  {i+1}. '{text}' | href='{l.get('href', '')}' | class='{l.get('class', '')}'")
        if len(links) > 20:
            print(f"  ... and {len(links)-20} more.")
            
        print(f"\nForms ({len(forms)}):")
        for i, f in enumerate(forms):
            print(f"  {i+1}. action='{f.get('action', '')}' | class='{f.get('class', '')}' | id='{f.get('id', '')}'")
            
        print("\nDone! Browser will close now.")
        browser.close()

if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        print("\nInspector aborted.")
        sys.exit(0)
