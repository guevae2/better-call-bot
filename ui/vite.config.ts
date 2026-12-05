import { defineConfig, type Plugin } from "vite";
import { viteSingleFile } from "vite-plugin-singlefile";

function trimZodBundle(): Plugin {
  return {
    name: "trim-zod-bundle",
    enforce: "pre",
    load(id) {
      const normId = id.replace(/\\/g, "/");
      if (normId.endsWith("/zod/v4/locales/index.js")) {
        return 'export { default as en } from "./en.js";\n';
      }
      if (normId.endsWith("/zod/v4/locales/en.js")) {
        return 'export default function () { return { localeError: () => "Invalid input" }; }\n';
      }
      if (normId.endsWith("/zod/v4/classic/from-json-schema.js")) {
        return "export function fromJSONSchema() { return {}; }\n";
      }
      if (normId.endsWith("/zod/v4/core/json-schema-processors.js")) {
        return "export const allProcessors = {}; export function aggregateChecks() {} export function toJSONSchema() { return {}; }\n";
      }
      if (normId.endsWith("/zod/v4/core/doc.js")) {
        return "export class Doc { write() {} compile() { return () => {}; } }\n";
      }
      if (normId.endsWith("/zod/v4/core/visit.js")) {
        return "export function visit(s) { return s; }\n";
      }
      if (normId.endsWith("/zod/v4/core/to-json-schema.js")) {
        return "export function toJSONSchema() { return {}; }\nexport function createStandardJSONSchemaMethod() { return () => ({}); }\nexport function createToJSONSchemaMethod() { return () => ({}); }\n";
      }
      if (normId.endsWith("/zod/v4/core/json-schema-generator.js")) {
        return "export class JSONSchemaGenerator {}\n";
      }
      if (normId.endsWith("/zod/v4/core/compile.js")) {
        return [
          'export const INVALID = Symbol.for("zod.compile.invalid");',
          "export class ZodCompileAsyncError extends Error {}",
          "export class ZodCompileUnsupportedError extends Error {}",
          "export function compile() { return undefined; }",
          "export function withParser(s) { return s; }",
          "export function compileFn() { return undefined; }",
        ].join("\n");
      }
      if (normId.endsWith("/zod/v3/index.js") || normId.endsWith("/zod/v3/external.js")) {
        return "export function object() { return {}; }\n";
      }
      if (normId.includes("/zod-to-json-schema/")) {
        return "export function zodToJsonSchema() { return {}; }\n";
      }
      return null;
    },
  };
}

export default defineConfig({
  plugins: [trimZodBundle(), viteSingleFile()],
  build: {
    outDir: "dist",
    emptyOutDir: true,
    minify: "esbuild",
    sourcemap: false,
    modulePreload: { polyfill: false },
    assetsInlineLimit: 100_000_000,
    rollupOptions: {
      output: {
        inlineDynamicImports: true,
      },
    },
  },
});
