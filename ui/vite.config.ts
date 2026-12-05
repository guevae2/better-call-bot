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
      if (normId.endsWith("/zod/v4/classic/in-out.js")) {
        return "export function input(s) { return s; } export function output(s) { return s; }\n";
      }
      if (normId.endsWith("/zod/v4/classic/deep-partial.js")) {
        return "export function deepPartial(s) { return s; }\n";
      }
      if (normId.endsWith("/zod/v4/classic/coerce.js")) {
        return "export function string() { return {}; } export function number() { return {}; } export function boolean() { return {}; } export function bigint() { return {}; } export function date() { return {}; }\n";
      }
      if (normId.endsWith("/zod/v4/core/regexes.js")) {
        return [
          'const r = /./, f = () => r;',
          'const d = `(?:(?:\\\\d\\\\d[2468][048]|\\\\d\\\\d[13579][26]|\\\\d\\\\d0[48]|[02468][048]00|[13579][26]00)-02-29|\\\\d{4}-(?:(?:0[13578]|1[02])-(?:0[1-9]|[12]\\\\d|3[01])|(?:0[469]|11)-(?:0[1-9]|[12]\\\\d|30)|(?:02)-(?:0[1-9]|1\\\\d|2[0-8])))`;',
          'export const date = new RegExp(`^${d}$`);',
          'function ts(a){const h=`(?:[01]\\\\d|2[0-3]):[0-5]\\\\d`;return typeof a.precision==="number"?a.precision===-1?h:a.precision===0?`${h}:[0-5]\\\\d`:`${h}:[0-5]\\\\d\\\\.\\\\d{${a.precision}}`:a.seconds?`${h}:[0-5]\\\\d(?:\\\\.\\\\d+)?`:`${h}(?::[0-5]\\\\d(?:\\\\.\\\\d+)?)?`;}',
          'export function time(a){return new RegExp(`^${ts(a)}$`);}',
          'export function datetime(a){const o=["Z"];if(a.offset)o.push(`([+-](?:[01]\\\\d|2[0-3]):[0-5]\\\\d)`);const q=`${ts({precision:a.precision,seconds:true})}(?:${o.join("|")})`;return new RegExp(`^${d}T(?:${a.local?`${q}|${ts({precision:a.precision})}`:q})$`);}',
          'export const anyString = /^[\\s\\S]{0,}$/;',
          'export const string = (p) => new RegExp(`^${p?`[\\\\s\\\\S]{${p.minimum??0},${p.maximum??""}}`:"[\\\\s\\\\S]*"}$`);',
          'export const bigint = /^-?\\d+n?$/, integer = /^-?\\d+$/, number = /^-?\\d+(?:\\.\\d+)?$/, boolean = /^(?:true|false)$/i;',
          'const _n = /^null$/i, _u = /^undefined$/i; export { _n as null, _u as undefined };',
          'export const httpProtocol = /^https?$/, lowercase = /^[^A-Z]*$/, uppercase = /^[^a-z]*$/, hex = /^[0-9a-fA-F]*$/;',
          'export const cuid=r,cuid2=r,ulid=r,xid=r,ksuid=r,nanoid=r,nanoidOfLength=f,duration=r,extendedDuration=r,guid=r,uuid=f,uuid4=r,uuid6=r,uuid7=r,email=r,html5Email=r,rfc5322Email=r,unicodeEmail=r,idnEmail=r,browserEmail=r,emoji=f,ipv4=r,ipv6=r,mac=f,cidrv4=r,cidrv6=r,base64=r,base64url=r,hostname=r,domain=r,e164=r,creditCard=r,currencyCode=r,iban=r,md5_hex=r,md5_base64=r,md5_base64url=r,sha1_hex=r,sha1_base64=r,sha1_base64url=r,sha256_hex=r,sha256_base64=r,sha256_base64url=r,sha384_hex=r,sha384_base64=r,sha384_base64url=r,sha512_hex=r,sha512_base64=r,sha512_base64url=r;',
        ].join("\n");
      }
      if (normId.endsWith("/zod/v4/core/errors.js")) {
        return [
          'import { $constructor } from "./core.js";',
          'import * as util from "./util.js";',
          'const init = (inst, def) => {',
          '  inst.name = "$ZodError";',
          '  Object.defineProperty(inst, "issues", { value: def, enumerable: false });',
          '  Object.defineProperty(inst, "message", { enumerable: true, configurable: true, get() { return this._zod.message ?? (this._zod.message = JSON.stringify(this._zod.def, util.jsonStringifyReplacer, 2)); }, set(v) { this._zod.message = v; } });',
          '  inst.toString = () => inst.message;',
          '};',
          'export const $ZodError = $constructor("$ZodError", init);',
          'export const $ZodRealError = $constructor("$ZodError", init, undefined, { Parent: Error });',
          'export function flattenError() { return { formErrors: [], fieldErrors: {} }; }',
          'export function formatError() { return { _errors: [] }; }',
          'export function treeifyError() { return { errors: [] }; }',
          'export function toDotPath(p) { return Array.isArray(p) ? p.join(".") : ""; }',
          'export function prettifyError(e) { return String(e?.message || ""); }',
        ].join("\n");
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
