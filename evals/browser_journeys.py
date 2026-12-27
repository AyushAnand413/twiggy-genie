"""Opt-in live browser evaluation. Creates synthetic accounts and orders on loopback."""

import argparse
import asyncio
import json
import re
from pathlib import Path
from time import monotonic

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CASES = json.loads(
    Path(__file__).with_name("chat_journeys.json").read_text(encoding="utf-8-sig")
)
SETUP = """
const [city,diet,budget,allergy]=profile;
const f=n=>page.locator('[name='+n+']'), click=s=>page.locator(s).click({timeout:6000});
if(page.url() !== origin + '/') await page.goto(origin);
await click('#account');
await page.locator('#logout, #change').first().waitFor({timeout:6000});
if(await page.locator('#logout').isVisible()){
  await click('#logout');
  await page.getByText('Sign in',{exact:true}).first().waitFor({timeout:6000});
  await click('#account');
}
await click('#change');
await f('login').fill('qa'+Date.now());
await f('password').fill('qa'+Math.random()+Math.random());
await f('city').selectOption(city);await f('diet').selectOption(diet);
await f('budget').fill(String(budget));await f('address').fill('Sample gate');
if(allergy)await page.locator('[value='+allergy+']').check();
await click('#panel button.primary');
await page.getByText('Profile',{exact:true}).first().waitFor({timeout:6500});
return true
"""
SEND = """
const answers=page.locator('#feed .answer'),n=await answers.count(),box=page.locator('#message');
if(!await box.isVisible())await page.locator("#launcher").click();
await box.fill(msg,{timeout:5000});await box.press('Enter');
const answer=answers.nth(n);
await answer.locator('p').first().waitFor({timeout:25000});
return {text:await answer.innerText(), cards:await answer.locator('article.card').allInnerTexts(),
 cart:await page.locator('#cart').innerText()}
"""


async def run_case(run, case, port):
    family, opening, second, third, index = case
    if family == "compare":
        profile = ["Bengaluru", "veg", 350, ""]
    elif family in ("swap", "position"):
        profile = ["Hyderabad", "eggetarian", 450, "dairy"]
    else:
        profile = ["Mumbai", "nonveg", 750, "peanut"]
    await run(SETUP, origin=f"http://127.0.0.1:{port}", profile=profile)

    async def say(msg):
        nonlocal turns, tools
        turns += 1
        reply = await run(SEND, msg=msg)
        if "unavailable" in reply["text"].lower() or "connect to" in reply["text"]:
            raise RuntimeError("Provider unavailable")
        match = re.search(r"(\d+) tool call", reply["text"])
        tools += int(match[1]) if match else 0
        return reply

    def meal(card):
        name, price = card.splitlines()[0].rsplit(" · ₹", 1)
        return name, int(price), int(re.search(r"Spice (\d)/5", card)[1])

    def check(condition, reason):
        if not condition:
            raise AssertionError(
                f"turn {turns} {reason}: {reply['text'].splitlines()[2][:96]}"
            )

    turns = tools = 0
    reply = await say(opening)
    cards = reply["cards"]
    check(len(cards) >= max(index, 2), "missing options")
    for card in cards:
        name, price, heat = meal(card)
        check(
            price <= profile[2]
            and (
                not profile[3] or profile[3] not in card.split("Listed allergens:")[-1]
            ),
            "profile",
        )
        if family == "compare":
            check(heat <= 2 and price < 350, "mild search")
        elif family in ("swap", "position"):
            check(heat >= 4, "hot search")
        else:
            check("chicken biryani" in name.lower(), "dish")
    reply = await say(second)
    if family == "compare":
        check(reply["cards"] == cards[:2], "comparison")
        reply = await say(third)
    pos = (
        index
        if family in ("compare", "position")
        else 2
        if re.search("second|Second", second)
        else 1
    )
    name, price, heat = meal(cards[pos - 1])
    line = f"1 × {name} · ₹{price}"
    check("Review your order" in reply["text"] and line in reply["text"], "selection")
    if family == "swap":
        reply = await say(third)
        options = reply["cards"]
        check(
            options
            and all(meal(c)[2] < heat and "dairy" not in c for c in options)
            and name in reply["cart"],
            "swap search",
        )
        new_name, price, _ = meal(options[0])
        reply = await say("Add the first one")
        if "switch restaurants?" in reply["text"]:
            reply = await say("yes")
        line = f"1 × {new_name} · ₹{price}"
    if family in ("quantity", "quote"):
        reply = await say(third)
        price *= index
        if family == "quote":
            check(
                f"₹{price}" in reply["text"]
                and "unchanged" in reply["text"]
                and "Review your order" not in reply["text"],
                "quote",
            )
            reply = await say("Make it two please")
        line = f"{index} × {name} · ₹{price}"
    check(
        line in reply["text"]
        and f"Review your order · ₹{price}" in reply["text"]
        and price <= profile[2],
        "review",
    )
    reply = await say("haan" if family == "quantity" else "yes")
    check(line in reply["text"] and f"PLACED · ₹{price}" in reply["text"], "receipt")
    # Let the website finish refreshing before the next synthetic user signs in.
    tracking = await run("""
        const order = page.locator('#tracking .order');
        await order.waitFor({timeout:6000});
        await page.locator('#cart .empty').waitFor({timeout:6000});
        return order.innerText()
    """)
    check(line in tracking and f"₹{price}" in tracking, "tracking")
    return turns, tools


async def main(args):
    params = StdioServerParameters(
        command="node",
        args=[
            args.cli,
            "--headless",
            "--isolated",
            "--browser",
            "chrome",
            "--viewport-size",
            "1440x900",
        ],
    )
    async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
        await client.initialize()

        async def run(src, **values):
            bindings = "".join(f"const {k}={json.dumps(v)};" for k, v in values.items())
            res = await client.call_tool(
                "browser_run_code_unsafe",
                {"code": "async page=>{" + bindings + src + "}"},
            )
            raw = (
                res.content[0]
                .text.split("### Ran")[0]
                .removeprefix("### Result")
                .strip()
            )
            if raw.startswith("### Error"):
                raise RuntimeError(raw[:160])
            return json.loads(raw)

        passed = 0
        for n in args.cases:
            start = monotonic()
            try:
                result = await run_case(run, CASES[n - 1], args.port)
                passed += 1
                status = f"PASS turns={result[0]} tools={result[1]}"
            except AssertionError as exc:
                status = f"FAIL {exc}"
            elapsed = monotonic() - start
            print(n, status, round(elapsed, 2), flush=True)
            await asyncio.sleep(max(0, 6.2 - elapsed))
        print(f"Passed {passed}/{len(args.cases)}")
        return passed == len(args.cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", required=True, help="Path to @playwright/mcp/cli.js")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument(
        "--cases",
        type=int,
        nargs="+",
        choices=range(1, len(CASES) + 1),
        default=list(range(1, len(CASES) + 1)),
    )
    raise SystemExit(int(not asyncio.run(main(parser.parse_args()))))
