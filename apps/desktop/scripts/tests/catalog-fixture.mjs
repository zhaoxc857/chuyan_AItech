// 仅模拟目录公开字段。保留题故意带有错误的绑定，用于检查客户端也会排除它们。
export function catalogFixture() {
  const names = { i: "面试官", c: "客户方对接人", p: "项目经理" };
  function task(key, codes) {
    return {
      scenarioStableKey: key, scenarioTitle: "情境 " + key.toUpperCase(), releaseId: "release-" + key,
      roleName: names[key[0].toLowerCase()], summary: "场景说明", goal: "说明你的做法。",
      estimatedMinutes: 8, modalitySupport: { text: true, voice: true },
      dimensionCodes: ["D1", "D5", "D6"], publishedAt: "2026-12-01T00:00:00Z",
      ...(codes === undefined ? {} : { boundCriterionCodes: codes }),
    };
  }
  return [
    ...["I01", "c01", "i02", "P01"].map(key => task(key, ["D1.2", "D5.1", "D5.2", "D6.2"])),
    task("i03"), task("i04", ["D5.1"]), task("i05", []), task("i06", ["D6.1"]),
    task("c02", ["D6.2"]), task("c03", ["D1.1"]), task("c04", ["D5.2"]),
    task("c05", ["D5.1"]), task("c06", ["D6.3"]),
    ...["p02", "p03", "p04", "p05", "p06"].map(key => task(key, ["D1.1"])),
    task("i07", ["D6.2", "D6.2"]), task("i08", ["D6.2"]),
    task("i09", ["D5.1"]), task("c07", ["D5.2"]),
  ];
}
