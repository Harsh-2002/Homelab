import { Plugin } from "@opencode/plugin"

type ModelSpec = {
  variants: readonly string[]
  defaultVariant: string
}

// Approved model catalog. Every entry has an explicit thinking level; the default
// variant is used when a caller names the model without one. OpenCode free models
// and the other Go models are deliberately not listed (owner decision, 2026-11-18).
const CATALOG: Record<string, ModelSpec> = {
  // OpenCode free models (Zen endpoints) for quick, low-stakes subagent tasks only. They need the
  // Console setting "Allow free endpoints that train on request data" (owner decision, 2026-12-10).
  "opencode/deepseek-v4.1-flash-free": { variants: ["low", "high", "max"], defaultVariant: "low" },
  "opencode/muse-ember-1.1-free": { variants: ["minimal", "low", "medium", "high", "xhigh", "max"], defaultVariant: "low" },
  // OpenCode Go models: DeepSeek V4.1 Flash 1017 and the two GLM-5.3 models. Max by default.
  "opencode-go/deepseek-v4.1-flash": { variants: ["low", "high", "max"], defaultVariant: "max" },
  "opencode-go/glm-5.3-flash": { variants: ["low", "high", "max"], defaultVariant: "max" },
  "opencode-go/glm-5.3": { variants: ["low", "high", "max"], defaultVariant: "max" },
  // OpenAI Codex: medium by default; high for demanding work.
  "openai/gpt-6.2-astra": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "openai/gpt-6.2-sol": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "openai/gpt-6-astra": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "openai/gpt-6.1-sol": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "openai/gpt-6.1-terra": { variants: ["none", "low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "openai/gpt-6-luna": { variants: ["none", "low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  // Anthropic API (per-token billing; saved accounts Personal and Chandra). Same models as
  // Claude Agent; variants match what OpenCode offers (Haiku also offers "none").
  "anthropic/claude-opus-5-5": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "anthropic/claude-sonnet-5-5": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "anthropic/claude-haiku-5-5": { variants: ["none", "low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "anthropic/claude-fable-5-2": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  // Claude Agent: medium by default; high for demanding work.
  "claude-agent/claude-opus-5-5": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "claude-agent/claude-sonnet-5-5": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "claude-agent/claude-haiku-5-5": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
  "claude-agent/claude-fable-5-2": { variants: ["low", "medium", "high", "xhigh", "max"], defaultVariant: "medium" },
}

const FALLBACK = "opencode-go/deepseek-v4.1-flash#max"
const ALLOWED_BASES = new Set(Object.keys(CATALOG))

function splitModel(ref: string): { base: string; variant?: string } {
  const hash = ref.indexOf("#")
  if (hash === -1) return { base: ref }
  return { base: ref.slice(0, hash), variant: ref.slice(hash + 1) }
}

// Return a model reference that is guaranteed to carry a supported variant.
// Unknown models return undefined; the caller decides the fallback.
function normalizeModel(ref: string): string | undefined {
  const { base, variant } = splitModel(ref)
  const spec = CATALOG[base]
  if (!spec) return undefined
  // A model without thinking levels takes no variant at all.
  if (spec.variants.length === 0) return base
  if (variant === undefined || !spec.variants.includes(variant)) {
    return `${base}#${spec.defaultVariant}`
  }
  return `${base}#${variant}`
}

export default Plugin.define({
  id: "model-allowlist",
  async setup(ctx) {
    // Keep the model picker inside the approved set. Variants are nested in
    // each model, so the base reference is the right key here.
    await ctx.model.transform((editor) => {
      for (const model of editor.list()) {
        const ref = `${model.providerID}/${model.id}`
        if (!ALLOWED_BASES.has(ref)) {
          editor.remove(model.providerID, model.id)
        }
      }
    })

    // Defense in depth: a subagent call cannot escape the catalog, and every
    // explicit model reference carries a valid thinking level. An unspecified
    // model is left alone so the subagent's configured default applies.
    await ctx.tool.hook("execute.before", (event) => {
      if (event.tool !== "subagent") return
      const input = event.input as { model?: string }
      if (typeof input.model === "string") {
        input.model = normalizeModel(input.model) ?? FALLBACK
      }
    })

    // Normalize the model on every request as well. This covers a model picked
    // directly in the session picker, which bypasses the subagent hook.
    // Title generation is skipped so a cheap background request does not get
    // promoted to #max.
    await ctx.session.hook("experimental.model.resolve", (event) => {
      if (event.kind === "title") return
      const ref = `${event.model.providerID}/${event.model.id}`
      const spec = CATALOG[ref]
      if (!spec || spec.variants.length === 0) return
      if (event.model.variant === undefined || !spec.variants.includes(event.model.variant)) {
        event.model = { ...event.model, variant: spec.defaultVariant }
      }
    })
  },
})
