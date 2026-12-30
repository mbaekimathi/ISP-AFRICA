"""Visual check for the technician pages: sign in as the seeded technician
delegate and capture the dashboard, tickets, onboard dialog and a ticket
popup in light + dark mode, desktop + mobile."""
import os
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8765"
OUT = r"C:\DEV OPS\SYSTEMS\isp\.verify-shots"
os.makedirs(OUT, exist_ok=True)


def set_theme(page, theme):
    page.evaluate(
        """(t) => {
            const root = document.documentElement;
            root.classList.toggle('dark', t === 'dark');
            root.style.colorScheme = t;
            window.localStorage.setItem('isp-centric-theme', t);
        }""",
        theme,
    )
    page.wait_for_timeout(500)


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto(f"{BASE}/login")
    page.wait_for_selector("#login-code", timeout=15000)
    page.fill("#login-code", "111111")
    page.fill("#password", "000000")
    page.click("button[type=submit]")
    page.wait_for_url("**/isp-technician/**", timeout=15000)
    page.wait_for_timeout(2500)
    set_theme(page, "light")
    page.screenshot(path=rf"{OUT}\tech-dash-light.png", full_page=True)
    set_theme(page, "dark")
    page.screenshot(path=rf"{OUT}\tech-dash-dark.png", full_page=True)

    # tickets page (dark)
    page.goto(f"{BASE}/isp-technician/EECCELZH/tickets")
    page.wait_for_timeout(2200)
    page.screenshot(path=rf"{OUT}\tech-tickets-dark.png", full_page=True)

    # ticket details popup
    eye = page.locator("button[aria-label='View ticket details']").first
    if eye.count():
        eye.click()
        page.wait_for_timeout(900)
        page.screenshot(path=rf"{OUT}\tech-ticket-popup-dark.png")
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)

    # onboard page + register popup
    page.goto(f"{BASE}/isp-technician/EECCELZH/onboard")
    page.wait_for_timeout(1800)
    page.screenshot(path=rf"{OUT}\tech-onboard-dark.png", full_page=True)
    page.locator("button", has_text="Onboard client").first.click()
    page.wait_for_timeout(900)
    page.screenshot(path=rf"{OUT}\tech-onboard-popup-dark.png")
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)

    # light mode + mobile viewport
    set_theme(page, "light")
    page.goto(f"{BASE}/isp-technician/EECCELZH/tickets")
    page.wait_for_timeout(1800)
    page.screenshot(path=rf"{OUT}\tech-tickets-light.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(600)
    page.screenshot(path=rf"{OUT}\tech-tickets-mobile-light.png", full_page=True)
    page.goto(f"{BASE}/isp-technician/EECCELZH/dashboard")
    page.wait_for_timeout(1800)
    page.screenshot(path=rf"{OUT}\tech-dash-mobile-light.png", full_page=True)
    browser.close()
print("done")
