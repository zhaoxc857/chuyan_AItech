/** 目录和对话共用同一组人物。历史会话只提供任务标识，不再请求可能已下架的新版本。 */
export function roleProfile(key: string) {
  if (/^i\d+/i.test(key)) return { key: "interview", label: "面试官" } as const;
  if (/^c\d+/i.test(key)) return { key: "client", label: "客户代表" } as const;
  if (/^p\d+/i.test(key)) return { key: "manager", label: "项目经理" } as const;
  return { key: "other", label: "对话角色" } as const;
}

type Portrait = ReturnType<typeof roleProfile>["key"] | "self";

export function RolePortrait({ person }: { person: Portrait }): React.JSX.Element {
  const female = person === "interview";
  const glasses = person === "manager";
  const self = person === "self";
  const tint = { interview: "#d4e6ff", client: "#ffdfbb", manager: "#c4f1e8", other: "#dddcff", self: "#cdeeea" }[person];
  const hair = female ? "#352d46" : "#233450";
  return (
    <svg aria-hidden="true" viewBox="0 0 64 64" className="cs-portrait" fill="none">
      <rect width="64" height="64" rx="21" fill={tint} />
      <path fill="#fff" opacity=".3" d="M0 0h52C32 4 10 35 0 49Z" />
      {female && <path fill={hair} d="M12 47c7-12-2-27 10-36C33 3 49 9 50 25c1 11-1 15 4 22-5 5-33 8-42 0Z" />}
      <path fill={self ? "#107d82" : glasses ? "#236475" : female ? "#3156a6" : "#34476c"} d="M5 66c1-12 9-18 24-20h7c15 2 22 8 23 20Z"/>
      <path fill="#fff" d="M22 47q10-4 20 0l-9 19h-2Z"/>
      <path fill="#f0a87d" d="M26 38h12v10l-6 6-6-6Z"/>
      <path fill="#ffbf93" d="M20 27c-6-4-6 9 1 8m23-8c6-4 6 9-1 8"/>
      <path fill="#ffcea6" d="M19 24q0-11 13-11t13 11v6c0 9-7 15-13 15s-13-6-13-15Z"/>
      <path fill={hair} d={female
        ? "M18 32C9 7 42 0 46 19l-1 10c-3-2-7-6-10-12-2 6-9 10-16 11Z"
        : self
          ? "M19 31c-4-5-5-14 0-16-2-4 5-7 10-6 6-5 16-1 16 5 6 1 5 12 0 16l-2-10-5 2-2-3q-6 5-14 2Z"
          : "M19 31c-5-9-3-18 2-18 4-8 19-8 24 0 5 2 4 11 0 18l-2-10q-9 0-16-5l-6 6Z"} />
      <g stroke={hair} strokeWidth="1.6" strokeLinecap="round">
        <path d="M26 29v1m12-1v1m-14-5 4-.5m8 0 4 .5" />
        {glasses && <path d="M21 27h9v4c-1 4-8 4-9 0Zm13 0h9v4c-1 4-8 4-9 0Zm-4 2h4" />}
      </g>
      <path d="M29 37q3 3 6 0" stroke="#ac584e" strokeWidth="1.5" strokeLinecap="round" />
      {female && <g fill="#ffecbd"><circle cx="18" cy="35" r="2"/><circle cx="46" cy="35" r="2"/></g>}
      {!self && <path d="m21 47-5 6 5 1-2 3 10 8Zm22 0 5 6-5 1 2 3-10 8Z" fill="#fff" opacity=".21"/>}
    </svg>
  );
}
