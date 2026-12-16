"""
Traffic generator: each simulated member is a fresh Chrome context, so a real, separate RUM session.

  .venv/bin/python generate.py --sessions 40 --mode both --concurrency 4

Scenario mix per chat turn (mirrors what we saw in Avery's UAT traces):
  normal 60% · slow_provider (orchestrator timeout -> "technical issue") 15%
  memory_403 12% · db_ssl 8% · escalate 5%
"""
import argparse, asyncio, random
from playwright.async_api import async_playwright

QUESTIONS = ["Can you help me find a doctor near me?", "What's the status of my last claim?",
             "What benefits do I have for preventive care?", "How much is on my benefits card?",
             "Can you find a doctor who takes my plan?", "Why was my claim denied?"]
SCENARIOS = [("normal", 60), ("slow_provider", 15), ("memory_403", 12), ("db_ssl", 8), ("escalate", 5)]
PAGES = ["/dashboard", "/claims", "/benefits", "/findcare"]


def pick():
    r = random.uniform(0, 100)
    for s, w in SCENARIOS:
        r -= w
        if r <= 0: return s
    return "normal"


async def member(browser, mode, i, sem):
    async with sem:
        ctx = await browser.new_context(viewport={"width": 1280, "height": 800})
        page = await ctx.new_page()
        try:
            await page.goto(f"http://localhost:9000/?mode={mode}", wait_until="load")
            await page.wait_for_function("window.DD_RUM && window.demo")
            for p in random.sample(PAGES, k=random.randint(1, 3)):
                await page.evaluate("p => demo.go(p)", p); await page.wait_for_timeout(random.randint(600, 1800))
            await page.click("#bubble")                                    # "click on Chat" RUM action
            await page.wait_for_timeout(800)
            for _ in range(random.randint(1, 3)):
                q, sc = random.choice(QUESTIONS), pick()
                if sc == "escalate": q = "I want to talk to an advocate"
                await page.evaluate("([q, s]) => demo.send(q, s)", [q, sc])
                print(f"  [{mode:6}] member {i:3}  {sc:14} {q}")
                await page.wait_for_timeout(random.randint(800, 2500))
            await page.wait_for_timeout(1500)
            await page.goto("about:blank")                                 # flushes the RUM batch
            await page.wait_for_timeout(2500)                              # let the unload batch reach intake
        except Exception as e:
            print(f"  member {i} error: {e}")
        finally:
            await ctx.close()


async def main(a):
    modes = ["before", "after"] if a.mode == "both" else [a.mode]
    sem = asyncio.Semaphore(a.concurrency)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=not a.show)
        await asyncio.gather(*[member(browser, modes[i % len(modes)], i, sem) for i in range(a.sessions)])
        await browser.close()
    print("done")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sessions", type=int, default=40)
    ap.add_argument("--mode", choices=["before", "after", "both"], default="both")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--show", action="store_true", help="show the browser windows")
    asyncio.run(main(ap.parse_args()))
