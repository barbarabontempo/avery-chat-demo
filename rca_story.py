"""
One scripted member for the end-to-end RCA walkthrough (RCA_WALKTHROUGH.md).

  .venv/bin/python rca_story.py            # after mode (all fixes)
  .venv/bin/python rca_story.py --before   # same story, Avery as instrumented today

The member opens the portal, asks one question that works, then asks to book a doctor and
gets the vague "technical issue" reply. The script prints the IDs a support ticket would
have, plus the IDs you'd uncover along the way. Everything is synthetic.
"""
import argparse, asyncio, datetime
from playwright.async_api import async_playwright


async def main(mode, show):
    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel="chrome", headless=not show)
        ctx = await b.new_context(viewport={"width": 1280, "height": 800})
        p = await ctx.new_page()
        await p.goto(f"http://localhost:9000/?mode={mode}"); await p.wait_for_function("window.DD_RUM && window.demo")
        start = datetime.datetime.now().astimezone()
        await p.evaluate("demo.go('/benefits')"); await p.wait_for_timeout(1200)
        await p.evaluate("demo.go('/findcare')"); await p.wait_for_timeout(1200)
        await p.click("#bubble"); await p.wait_for_timeout(800)
        r1 = await p.evaluate("demo.send('What benefits do I have for preventive care?', 'normal')")
        await p.wait_for_timeout(1500)
        r2 = await p.evaluate("demo.send('Can you find a doctor near me and book a visit?', 'slow_provider')")
        ids = await p.evaluate("({rum: DD_RUM.getInternalContext().session_id, user: DD_RUM.getUser(), conv: demo.conversationId})")
        await p.wait_for_timeout(2000); await p.goto("about:blank"); await p.wait_for_timeout(3000)
        await b.close()

    print(f"\nMode: {mode}    Started: {start:%Y-%m-%d %H:%M:%S %Z}")
    print(f"Turn 1 reply: {r1['reply']}")
    print(f"Turn 2 reply: {r2['reply']}   (fallback={r2['fallback']})")
    print("\nWhat the support ticket would say:")
    print(f"  member id (usr.id) : {ids['user'].get('id', '(none: before mode sets a name, not an id)')}")
    if mode == "before": print(f"  usr.name           : {ids['user'].get('name')}")
    print(f"  time               : about {start:%H:%M} {start:%Z}, 'Avery said there was a technical issue'")
    print("\nIDs you'll uncover during the RCA (don't start with these):")
    print(f"  RUM session id     : {ids['rum']}")
    print(f"  conversation id    : {ids['conv']}")
    print("\nData takes ~1-2 minutes to show up. Follow RCA_WALKTHROUGH.md.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", action="store_true")
    ap.add_argument("--show", action="store_true", help="watch the browser")
    a = ap.parse_args()
    asyncio.run(main("before" if a.before else "after", a.show))
