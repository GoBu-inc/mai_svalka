import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { build } from "esbuild";

const entry = process.argv[2];
if (!entry) {
  process.stderr.write("Usage: node tests/run_ts_test.mjs <path-to-test.ts>\n");
  process.exit(2);
}

const tag = basename(entry).replace(/[^a-zA-Z0-9._-]/g, "_");
const workDir = mkdtempSync(join(tmpdir(), `mai-test-${tag}-`));
const outfile = join(workDir, `${tag}.mjs`);
const needsHappyDomPreload = readFileSync(entry, "utf8").includes("happyDomPreload");
const preloadOut = join(workDir, "happyDomPreload.mjs");

const viteAssetPlugin = {
  name: "vite-url-stub",
  setup(pluginBuild) {
    pluginBuild.onResolve({ filter: /\?url$/ }, (args) => ({
      path: args.path,
      namespace: "vite-url-stub",
    }));
    pluginBuild.onLoad({ filter: /.*/, namespace: "vite-url-stub" }, (args) => ({
      contents: `export default ${JSON.stringify(args.path)};`,
      loader: "js",
    }));
  },
};

const commonEsbuild = {
  bundle: true,
  platform: "node",
  format: "esm",
  target: "node20",
  plugins: [viteAssetPlugin],
  define: {
    "import.meta.env": '{"VITE_TG_BOT_URL":""}',
  },
  banner: {
    js: 'import { createRequire as __maiCreateRequire } from "node:module"; const require = __maiCreateRequire(import.meta.url);',
  },
  alias: {
    "@": fileURLToPath(new URL("../src", import.meta.url)),
  },
  logLevel: "error",
};

if (needsHappyDomPreload) {
  await build({
    ...commonEsbuild,
    entryPoints: ["tests/happyDomPreload.ts"],
    outfile: preloadOut,
  });
}

await build({
  ...commonEsbuild,
  entryPoints: [entry],
  outdir: workDir,
  entryNames: tag,
  chunkNames: "chunk-[hash]",
  splitting: true,
  outExtension: { ".js": ".mjs" },
});

try {
  const extraArgs = process.argv.slice(3);
  const nodeMajor = Number.parseInt(process.versions.node.split(".")[0] ?? "20", 10);
  const testFlags = nodeMajor >= 22 ? ["--test", "--test-force-exit"] : ["--test"];
  const nodeArgs = needsHappyDomPreload
    ? ["--import", pathToFileURL(preloadOut).href, ...testFlags, ...extraArgs, outfile]
    : [...testFlags, ...extraArgs, outfile];
  const result = spawnSync(process.execPath, nodeArgs, {
    stdio: "inherit",
    timeout: 15_000,
  });
  process.exitCode = result.status ?? 1;
} finally {
  rmSync(workDir, { recursive: true, force: true });
}
