import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import { PartialSaveError, adminBillingFailureMessage, fieldErrors, visibleFields } from "@/lib/adminBillingModel"
import {
  CREDIT_RATE_FIELDS,
  advanceFree,
  marginRateLine,
  marketComparison,
  marketLine,
  SETTINGS_FIELDS,
  creditRateClearBody,
  creditRateSetBody,
  creditRateUnchanged,
  creditRateValues,
  dropsTier,
  isStaleWrite,
  llmConfirmChecks,
  llmPriceBody,
  llmPriceChecks,
  llmPriceClearBody,
  llmPriceFields,
  llmPriceValues,
  settingsBody,
  settingsNothingChanged,
  settingsValues,
  shiftDecimal,
  staleBlock,
  trimDecimal,
  unitsPerMajor,
  unusualRateNames,
  usdPerMtok,
} from "@/lib/adminRatesModel"
import { fx } from "./support/billingFixtures"

const settings = fx.billingSettings
const [tiered, flat, unpriced] = fx.llmModels
const api = (status: number, code: string) => new ApiError(status, "x", { code, message: "m" })

describe("billing rules form", () => {
  const errs = (over: Record<string, string>) => fieldErrors(SETTINGS_FIELDS, { ...settingsValues(settings), ...over })

  it("holds each setting to the server's range", () => {
    expect(errs({})).toEqual({})
    expect(errs({ creditValidityMonths: "0" }).creditValidityMonths).toMatch(/from 1 to 120/)
    expect(errs({ creditValidityMonths: "121" }).creditValidityMonths).toMatch(/from 1 to 120/)
    expect(errs({ graceDays: "8" }).graceDays).toMatch(/from 1 to 7/)
    expect(errs({ graceDays: "0" }).graceDays).toMatch(/from 1 to 7/)
    expect(errs({ priceChangeNoticeDays: "6" }).priceChangeNoticeDays).toMatch(/from 7 to 90/)
    expect(errs({ priceChangeNoticeDays: "91" }).priceChangeNoticeDays).toMatch(/from 7 to 90/)
    expect(errs({ maxExtraSeats: "10001" }).maxExtraSeats).toMatch(/from 1 to 10,000/)
    expect(errs({ maxExtraSeats: "10000", graceDays: "7", priceChangeNoticeDays: "90", creditValidityMonths: "120" })).toEqual({})
    expect(errs({ graceDays: "2.5" }).graceDays).toMatch(/whole number/)
  })

  it("lets the two decimals be empty, and refuses a bad one", () => {
    expect(errs({ marginEgpPerUsd: "", codeExecutionUsdPerHour: "" })).toEqual({})
    expect(errs({ marginEgpPerUsd: "50.12345" }).marginEgpPerUsd).toMatch(/at most 4 decimal places/)
    expect(errs({ marginEgpPerUsd: "0" }).marginEgpPerUsd).toMatch(/above 0/)
    expect(errs({ codeExecutionUsdPerHour: "0.5" })).toEqual({})
    expect(errs({ codeExecutionUsdPerHour: "-1" }).codeExecutionUsdPerHour).toBeDefined()
  })

  it("sends only the changed fields, always with expectedVersion and the reason", () => {
    const body = settingsBody({ ...settingsValues(settings), graceDays: "5" }, "longer grace", settings)
    expect(body).toEqual({ graceDays: 5, expectedVersion: 4, reason: "longer grace" })
    const two = settingsBody({ ...settingsValues(settings), creditValidityMonths: "24", marginEgpPerUsd: "52.5" }, "r", settings)
    expect(two).toEqual({ creditValidityMonths: 24, marginEgpPerUsd: "52.5", expectedVersion: 4, reason: "r" })
  })

  it("clears an optional decimal with null, and does not call a re-typed same value a change", () => {
    expect(settingsBody({ ...settingsValues(settings), marginEgpPerUsd: "" }, "r", settings)).toMatchObject({ marginEgpPerUsd: null })
    const withHour = { ...settings, codeExecutionUsdPerHour: "0.500000" }
    expect(settingsBody({ ...settingsValues(withHour), codeExecutionUsdPerHour: "0.5" }, "r", withHour)).toEqual({ expectedVersion: 4, reason: "r" })
    expect(settingsBody({ ...settingsValues(settings), marginEgpPerUsd: "50.0" }, "r", settings)).toEqual({ expectedVersion: 4, reason: "r" })
  })

  it("refuses to save when nothing changed", () => {
    expect(settingsNothingChanged(settingsValues(settings), settings)).toEqual(["Nothing has changed. Change a value to save."])
    expect(settingsNothingChanged({ ...settingsValues(settings), graceDays: "4" }, settings)).toEqual([])
  })

  it("shows the unusual-price box only after the server asks, and sends it with a changed hour price", () => {
    const shown = (error: unknown) => visibleFields(SETTINGS_FIELDS, settingsValues(settings), error).some((f) => f.name === "confirmUnusualPrice")
    expect(shown(null)).toBe(false)
    expect(shown(api(422, "unusual_price"))).toBe(true)
    const ticked = { ...settingsValues(settings), codeExecutionUsdPerHour: "900", confirmUnusualPrice: true }
    expect(settingsBody(ticked, "r", settings)).toMatchObject({ codeExecutionUsdPerHour: "900", confirmUnusualPrice: true })
    expect(settingsBody({ ...settingsValues(settings), graceDays: "4", confirmUnusualPrice: true }, "r", settings)).not.toHaveProperty("confirmUnusualPrice")
  })
})

describe("credit conversion", () => {
  it("shows 1 EGP as 100 piasters without float drift", () => {
    expect(shiftDecimal("12.500000", 2)).toBe("1250")
    expect(shiftDecimal("0.125", 2)).toBe("12.5")
    expect(shiftDecimal("0.001", 2)).toBe("0.1")
    expect(unitsPerMajor("12.500000")).toBe("1,250")
    expect(unitsPerMajor("0.070000")).toBe("7")
    expect(trimDecimal("3.500000")).toBe("3.5")
    expect(trimDecimal("50")).toBe("50")
  })

  it("validates the rate: above zero, at most 6 places", () => {
    const e = (v: string) => fieldErrors(CREDIT_RATE_FIELDS, { unitsPerMinor: v }).unitsPerMinor
    expect(e("")).toBe("Units per piaster is required.")
    expect(e("0")).toMatch(/above 0/)
    expect(e("1.1234567")).toMatch(/6 decimal places/)
    expect(e("12.5")).toBeUndefined()
  })

  it("creates with a null expectedVersion and replaces with the version read", () => {
    expect(creditRateSetBody({ unitsPerMinor: "10" }, "first rate", null)).toEqual({ unitsPerMinor: "10", expectedVersion: null, reason: "first rate" })
    expect(creditRateSetBody({ unitsPerMinor: "15" }, "raise", fx.creditRate)).toEqual({ unitsPerMinor: "15", expectedVersion: 2, reason: "raise" })
    expect(creditRateUnchanged(creditRateValues(fx.creditRate), fx.creditRate)).toHaveLength(1)
    expect(creditRateUnchanged({ unitsPerMinor: "13" }, fx.creditRate)).toEqual([])
  })

  it("always confirms the stop when clearing", () => {
    expect(creditRateClearBody("retire it", fx.creditRate)).toEqual({ expectedVersion: 2, confirmStopConversions: true, reason: "retire it" })
  })
})

describe("AI token prices", () => {
  const values = (m: typeof tiered, over: Record<string, string | boolean> = {}) => ({ ...llmPriceValues(m), ...over })
  const noTier = { tierThresholdTokens: "", tier2InputUsdPerMtok: "", tier2OutputUsdPerMtok: "" }
  const names = (m: typeof tiered, v: Record<string, string | boolean>) => visibleFields(llmPriceFields(m), v, null).map((f) => f.name)

  it("starts from the override, else from the built-in price", () => {
    expect(llmPriceValues(tiered)).toMatchObject({ inputUsdPerMtok: "0.1", outputUsdPerMtok: "0.5", tierThresholdTokens: "100000", tier2InputUsdPerMtok: "0.5", tier2OutputUsdPerMtok: "2.5" })
    expect(llmPriceValues(flat)).toMatchObject({ inputUsdPerMtok: "0.25", outputUsdPerMtok: "2.2" })
    expect(llmPriceValues(unpriced)).toMatchObject({ inputUsdPerMtok: "", outputUsdPerMtok: "" })
  })

  it("leaves the cache rates empty (use the built-in rate) unless an override already set them", () => {
    expect(llmPriceValues(tiered)).toMatchObject({ cachedInputUsdPerMtok: "", cacheWrite5mUsdPerMtok: "", cacheWrite1hUsdPerMtok: "" })
    const withCache = { ...flat, override: { ...flat.override!, cachedInputUsdPerMtok: "0.02" } }
    expect(llmPriceValues(withCache).cachedInputUsdPerMtok).toBe("0.02")
    expect(llmPriceBody(values(tiered), "r", tiered)).toMatchObject({ cachedInputUsdPerMtok: null, cacheWrite5mUsdPerMtok: null })
  })

  it("warns about a flat rate only for a tiered built-in row whose override has no tier 2", () => {
    expect(dropsTier(values(tiered), tiered)).toBe(false)
    expect(names(tiered, values(tiered))).not.toContain("dropsTierNotice")
    expect(dropsTier(values(tiered, noTier), tiered)).toBe(true)
    expect(names(tiered, values(tiered, noTier))).toEqual(expect.arrayContaining(["dropsTierNotice", "confirmDropTier"]))
    expect(dropsTier(values(flat, noTier), flat)).toBe(false)
    expect(names(flat, values(flat))).not.toContain("dropsTierNotice")
    expect(dropsTier(values(unpriced, noTier), unpriced)).toBe(false)
  })

  it("requires the flat-rate box to be ticked before it saves, and sends the flag only then", () => {
    const flatTiered = values(tiered, noTier)
    expect(llmConfirmChecks(flatTiered, tiered)).toHaveLength(1)
    const ticked = values(tiered, { ...noTier, confirmDropTier: true })
    expect(llmConfirmChecks(ticked, tiered)).toEqual([])
    expect(llmPriceBody(ticked, "r", tiered)).toMatchObject({ confirmDropTier: true })
    expect(llmPriceBody(values(tiered), "r", tiered)).not.toHaveProperty("confirmDropTier")
  })

  it("flags prices under 1/100 or over 100 times the built-in, and sends the flag when ticked", () => {
    expect(unusualRateNames(values(flat), flat)).toEqual([])
    expect(unusualRateNames(values(flat, { inputUsdPerMtok: "0.002" }), flat)).toEqual(["inputUsdPerMtok"])
    expect(unusualRateNames(values(flat, { outputUsdPerMtok: "251" }), flat)).toEqual(["outputUsdPerMtok"])
    expect(unusualRateNames(values(flat, { outputUsdPerMtok: "250" }), flat)).toEqual([])
    expect(unusualRateNames(values(unpriced, { inputUsdPerMtok: "9999" }), unpriced)).toEqual([])
    const typo = values(flat, { inputUsdPerMtok: "0.002" })
    expect(llmConfirmChecks(typo, flat)).toHaveLength(1)
    expect(llmPriceBody({ ...typo, confirmUnusualPrice: true }, "r", flat)).toMatchObject({ confirmUnusualPrice: true })
    expect(llmPriceBody(values(flat), "r", flat)).not.toHaveProperty("confirmUnusualPrice")
  })

  it("sends confirmDropTier whenever it is ticked, even for a row the page sees as flat (the server reads the vendor row)", () => {
    const err = new ApiError(422, "x", { code: "override_drops_tier", message: "m" })
    expect(visibleFields(llmPriceFields(flat), values(flat), err).map((f) => f.name)).toContain("confirmDropTier")
    expect(llmPriceBody(values(flat, { confirmDropTier: true }), "r", flat).confirmDropTier).toBe(true)
    expect(llmPriceBody(values(flat), "r", flat)).not.toHaveProperty("confirmDropTier")
  })

  it("shows a confirmation the server asked for even when the form did not predict it", () => {
    const shown = (error: unknown) => visibleFields(llmPriceFields(flat), values(flat), error).map((f) => f.name)
    expect(shown(null)).not.toContain("confirmUnusualPrice")
    expect(shown(api(422, "unusual_price"))).toContain("confirmUnusualPrice")
    expect(shown(api(422, "override_drops_tier"))).toContain("confirmDropTier")
  })

  it("sends per-million prices as decimal strings, optional ones as null, and the version read", () => {
    const body = llmPriceBody(values(flat, { inputUsdPerMtok: "0.95", cachedInputUsdPerMtok: "0.100000" }), "match vendor", flat)
    expect(body).toEqual({
      inputUsdPerMtok: "0.95",
      outputUsdPerMtok: "2.2",
      cachedInputUsdPerMtok: "0.1",
      cacheWrite5mUsdPerMtok: null,
      cacheWrite1hUsdPerMtok: null,
      tierThresholdTokens: null,
      tier2InputUsdPerMtok: null,
      tier2OutputUsdPerMtok: null,
      expectedVersion: 3,
      reason: "match vendor",
    })
    expect(typeof body.inputUsdPerMtok).toBe("string")
    expect(llmPriceBody(values(tiered), "r", tiered)).toMatchObject({ expectedVersion: null, tierThresholdTokens: 100000, tier2InputUsdPerMtok: "0.5" })
  })

  it("needs input and output, bounds them, and keeps the three tier fields together", () => {
    const e = (m: typeof tiered, over: Record<string, string>) => fieldErrors(llmPriceFields(m), values(m, over))
    expect(e(unpriced, {}).inputUsdPerMtok).toBe("Input (USD per million tokens) is required.")
    expect(e(flat, { outputUsdPerMtok: "1001" }).outputUsdPerMtok).toMatch(/above 0 and at most 1,000/)
    expect(e(flat, { inputUsdPerMtok: "1.1234567" }).inputUsdPerMtok).toMatch(/6 decimal places/)
    expect(llmPriceChecks(values(flat))).toEqual([])
    expect(llmPriceChecks(values(tiered))).toEqual([])
    expect(llmPriceChecks(values(tiered, { tier2OutputUsdPerMtok: "" }))).toHaveLength(1)
    expect(llmPriceChecks(values(flat, { tierThresholdTokens: "1000" }))).toHaveLength(1)
  })

  it("clears with the version read", () => {
    expect(llmPriceClearBody("retire", { version: 3 })).toEqual({ expectedVersion: 3, reason: "retire" })
  })

  it("formats prices per million tokens", () => {
    expect(usdPerMtok("3.000000")).toBe("$3.00")
    expect(usdPerMtok("0.075000")).toBe("$0.075")
    expect(usdPerMtok("1250.5")).toBe("$1,250.50")
    expect(usdPerMtok(null)).toBe("None")
  })
})

describe("market reference hint", () => {
  const ref = fx.billingSettings.marketReference!
  it("reads the rate to two decimals and the date in the reader's locale", () => {
    expect(marketLine(ref, "en-GB")).toBe("Market rate: 1 USD = 53.74 EGP · 17 Nov")
    expect(marketLine(ref, "en-US")).toBe("Market rate: 1 USD = 53.74 EGP · Nov 17")
  })

  it("notes a difference only beyond 10%, in plain words", () => {
    expect(marketComparison("60", ref)).toBe("Yours is 12% higher.")
    expect(marketComparison("45", ref)).toBe("Yours is 16% lower.")
    expect(marketComparison("50", ref)).toBeNull()
    expect(marketComparison("59.11", ref)).toBeNull() // 9.99% over
    expect(marketComparison(null, ref)).toBeNull()
    expect(marketComparison("", ref)).toBeNull()
  })

  it("agrees with its own number at the 10% edge: nothing prints as 10%", () => {
    const fifty = { ...ref, rate: "50" }
    expect(marketComparison("55", fifty)).toBeNull() // exactly 10%
    expect(marketComparison("55.2", fifty)).toBeNull() // 10.4% would print as "10%"
    expect(marketComparison("55.3", fifty)).toBe("Yours is 11% higher.") // 10.6%
    expect(marketComparison("44.8", fifty)).toBeNull() // 10.4% lower
    expect(marketComparison("44.7", fifty)).toBe("Yours is 11% lower.") // 10.6% lower
  })

  it("names the UTC day whatever zone the reader's machine is in", () => {
    const before = process.env.TZ
    try {
      for (const zone of ["America/Los_Angeles", "Pacific/Honolulu", "Pacific/Kiritimati"]) {
        process.env.TZ = zone
        // 2026-11-17T00:00Z is still 16 Nov on the US coast: dropping the UTC zone prints "16 Nov".
        expect(new Date("2026-11-17T00:00:00Z").getDate()).toBe(zone === "Pacific/Kiritimati" ? 17 : 16)
        expect(marketLine(ref, "en-GB")).toBe("Market rate: 1 USD = 53.74 EGP · 17 Nov")
      }
    } finally {
      if (before === undefined) delete process.env.TZ
      else process.env.TZ = before
    }
  })

  it("never reaches a form value or a save body", () => {
    const withRef = settingsValues(fx.billingSettings)
    expect(Object.keys(withRef)).not.toContain("marketReference")
    expect(SETTINGS_FIELDS.map((f) => f.name)).not.toContain("marketReference")
    const body = settingsBody({ ...withRef, graceDays: "5" }, "r", fx.billingSettings)
    expect(body).toEqual({ graceDays: 5, expectedVersion: 4, reason: "r" })
    expect(settingsNothingChanged(withRef, fx.billingSettings)).toHaveLength(1)
    const noRef = { ...fx.billingSettings, marketReference: null }
    expect(settingsValues(noRef)).toEqual(withRef)
  })
})

describe("billing rules exchange rate line", () => {
  const base = fx.billingSettings
  const market = { rate: "53.741239", source: "open.er-api.com", asOf: "2026-12-05" }

  it("reads the override first, then the daily market rate with its feed and date", () => {
    expect(marginRateLine({ ...base, marginEgpPerUsd: "49.5000" })).toBe("Override: 49.5 EGP per USD")
    expect(
      marginRateLine({ ...base, marginEgpPerUsd: null, marketReference: market, effectiveEgpPerUsd: "53.7412", effectiveEgpPerUsdSource: "market" }),
    ).toBe("Market rate: 53.7412 EGP per USD (open.er-api.com, as of 2026-12-05, updated daily)")
  })

  it("says so when there is no override and no market reading", () => {
    expect(marginRateLine({ ...base, marginEgpPerUsd: null, marketReference: null, effectiveEgpPerUsd: null, effectiveEgpPerUsdSource: null })).toBe(
      "Not available right now",
    )
  })

  it("labels the field as the override and says empty uses the market rate", () => {
    const f = SETTINGS_FIELDS.find((x) => x.name === "marginEgpPerUsd")!
    expect(f.label).toBe("EGP per USD override")
    expect(f.hint).toBe("Leave empty to use the daily market rate.")
  })

  it("starts the form empty with no override, and saving it empty clears a set override", () => {
    const none = { ...base, marginEgpPerUsd: null, effectiveEgpPerUsd: "53.7412", effectiveEgpPerUsdSource: "market" as const }
    expect(settingsValues(none).marginEgpPerUsd).toBe("")
    expect(settingsBody({ ...settingsValues(none), graceDays: "5" }, "r", none)).toEqual({ graceDays: 5, expectedVersion: 4, reason: "r" })
    expect(settingsBody({ ...settingsValues(base), marginEgpPerUsd: "" }, "r", base)).toMatchObject({ marginEgpPerUsd: null })
  })

  it("never writes the effective rate back", () => {
    const withEffective = settingsValues(base)
    expect(Object.keys(withEffective)).not.toContain("effectiveEgpPerUsd")
    expect(SETTINGS_FIELDS.map((f) => f.name)).not.toContain("effectiveEgpPerUsd")
  })
})

describe("free allowances after a half-saved pair", () => {
  it("moves the audience that landed to the returned row and version, and leaves the other alone", () => {
    const free = fx.adminCatalogue.freeAllowances
    const row = { audience: "student" as const, creditPackId: "fs", units: 400, validDays: 90, version: 3 }
    const next = advanceFree(free, new PartialSaveError(["a"], "b", new ApiError(500, "x"), [row]))
    expect(next).toMatchObject({ studentSignupUnits: 400, studentSignupExpiryDays: 90, studentVersion: 3, teacherSignupUnits: 1000, teacherVersion: 3 })
    expect(advanceFree(free, new ApiError(500, "x"))).toBe(free)
  })
})

describe("ranges match the server's ceilings", () => {
  it("code execution hour at most 100", () => {
    const e = (v: string) => fieldErrors(SETTINGS_FIELDS, { ...settingsValues(settings), codeExecutionUsdPerHour: v }).codeExecutionUsdPerHour
    expect(e("100")).toBeUndefined()
    expect(e("100.01")).toBe("Code execution (USD per container hour) must be above 0 and at most 100.")
    expect(e("500")).toBeDefined()
  })

  it("units per piaster at most 100,000", () => {
    const e = (v: string) => fieldErrors(CREDIT_RATE_FIELDS, { unitsPerMinor: v }).unitsPerMinor
    expect(e("100000")).toBeUndefined()
    expect(e("100000.5")).toBe("Units per piaster must be above 0 and at most 100,000.")
  })

  it("tier 2 threshold from 1 to 10,000,000 tokens", () => {
    const e = (v: string) => fieldErrors(llmPriceFields(tiered), { ...llmPriceValues(tiered), tierThresholdTokens: v }).tierThresholdTokens
    expect(e("10000000")).toBeUndefined()
    expect(e("10000001")).toBe("Tier 2 starts above (input tokens) must be a whole number from 1 to 10,000,000.")
    expect(e("0")).toBeDefined()
  })
})

describe("stale writes and friendly codes", () => {
  it("sees a stale write behind a half-saved allowance pair", () => {
    const pair = new PartialSaveError(["the student free allowance"], "the teacher signup credits", api(409, "stale_write"))
    expect(isStaleWrite(pair)).toBe(true)
    expect(staleBlock(pair)).not.toBeNull()
    expect(staleBlock(new PartialSaveError(["a"], "b", api(422, "unusual_price")))).toBeNull()
  })

  it("reads every reload code, and blocks the same submit afterwards", () => {
    for (const code of ["stale_write", "credit_rate_exists", "credit_rate_not_set", "llm_price_exists", "llm_price_not_set"]) {
      expect(isStaleWrite(api(409, code))).toBe(true)
    }
    expect(staleBlock(api(409, "stale_write"))).not.toBeNull()
    expect(isStaleWrite(api(409, "refund_in_flight"))).toBe(false)
    expect(isStaleWrite(api(422, "unusual_price"))).toBe(false)
    expect(staleBlock(null)).toBeNull()
  })

  it("says someone changed it, and names each new code in plain words", () => {
    const say = (status: number, code: string) => adminBillingFailureMessage(api(status, code), "save")
    expect(say(409, "stale_write")).toMatch(/^Someone changed this while you were editing\./)
    expect(say(409, "credit_rate_exists")).toMatch(/rate was set/)
    expect(say(404, "credit_rate_not_set")).toMatch(/no rate to clear|no longer exists/)
    expect(say(409, "llm_price_exists")).toMatch(/override was set/)
    expect(say(409, "llm_price_not_set")).toMatch(/no override to clear/)
    expect(say(422, "unusual_price")).toMatch(/Tick the box/)
    expect(say(422, "override_drops_tier")).toMatch(/flat rate/)
  })

  it("shows the server's own sentence for any other 422", () => {
    const err = new ApiError(422, "x", { code: "invalid_setting", message: "graceDays must be between 1 and 7." })
    expect(adminBillingFailureMessage(err, "save")).toBe("graceDays must be between 1 and 7.")
  })
})
