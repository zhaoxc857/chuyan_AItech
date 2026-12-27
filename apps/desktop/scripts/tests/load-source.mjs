import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, isAbsolute, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { compileFunction } from "node:vm";
import ts from "typescript";

const sourceRoot = fileURLToPath(new URL("../../src/", import.meta.url));

/** 在内存中转译真实 TS/TSX 与 @/ 导入；依赖仍使用现有包，不生成文件或启动服务。 */
export function createSourceLoader({ mocks = {} } = {}) {
  const cache = new Map();

  function loadSource(path) {
    const local = relative(sourceRoot, path);
    if (isAbsolute(local) || local === ".." || local.startsWith("../") || local.startsWith("..\\")) {
      throw new Error("测试只允许加载 desktop/src 内的源码");
    }
    const filename = [path, `${path}.ts`, `${path}.tsx`].find((candidate) => /\.tsx?$/.test(candidate) && existsSync(candidate));
    if (!filename) throw new Error(`找不到测试源码：${path}`);
    if (cache.has(filename)) return cache.get(filename).exports;

    const { outputText, diagnostics = [] } = ts.transpileModule(readFileSync(filename, "utf8"), {
      fileName: filename,
      compilerOptions: {
        target: ts.ScriptTarget.ES2022,
        module: ts.ModuleKind.CommonJS,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
      },
      reportDiagnostics: true,
    });
    if (diagnostics.some((item) => item.category === ts.DiagnosticCategory.Error)) {
      throw new Error(ts.formatDiagnosticsWithColorAndContext(diagnostics, {
        getCurrentDirectory: () => sourceRoot,
        getCanonicalFileName: (name) => name,
        getNewLine: () => "\n",
      }));
    }

    const loadedModule = { exports: {} };
    cache.set(filename, loadedModule);
    const requirePackage = createRequire(filename);
    const requireSource = (specifier) => {
      if (Object.hasOwn(mocks, specifier)) return mocks[specifier];
      if (specifier === "../../../../contracts/engagement.json") return requirePackage(specifier);
      if (specifier.startsWith("@/")) return loadSource(resolve(sourceRoot, specifier.slice(2)));
      if (specifier.startsWith(".")) return loadSource(resolve(dirname(filename), specifier));
      return requirePackage(specifier);
    };
    compileFunction(outputText, ["require", "module", "exports"], { filename })(requireSource, loadedModule, loadedModule.exports);
    return loadedModule.exports;
  }

  return (path) => loadSource(resolve(sourceRoot, path));
}
