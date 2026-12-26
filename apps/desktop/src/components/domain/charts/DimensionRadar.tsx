import type { DimensionResult } from "@/types/models";
import { dimensionScoreText } from "../DimensionTable";

export interface DimensionRadarProps {
  dimensions: DimensionResult[];
  scenarioTitle?: string;
}

const CENTER = 180;
const RADIUS = 116;
const SERIES = "var(--cs-chart-1)";

/** 只在相邻两个维度都有分数时连线。缺测不落点，真实的零分落在中心。 */
export function DimensionRadar({ dimensions, scenarioTitle }: DimensionRadarProps): React.JSX.Element {
  const axes = dimensions.map((dimension, index) => {
    const angle = (index * 2 * Math.PI) / dimensions.length;
    const at = (r: number) => ({
      x: CENTER - r * Math.sin(angle),
      y: CENTER - r * Math.cos(angle),
    });
    const score = dimension.score;
    return {
      dimension, at, label: at(144),
      dot: score === null ? null : at(RADIUS * score / 100),
    };
  });
  const complete = axes.length === 6 && axes.every(({ dot }) => dot !== null);
  const empty = axes.every(({ dot }) => dot === null);
  const points = (vertices: { x: number; y: number }[]) =>
    vertices.map(({ x, y }) => `${x},${y}`).join(" ");

  return (
    <div className="flex w-full justify-center" data-chart-ready="true">
      <svg aria-hidden="true" className="h-[360px] w-full max-w-[400px]" viewBox="0 0 360 360">
        <title>{scenarioTitle} 六维雷达</title>
        <g stroke="var(--cs-chart-grid)" fill="none">
          {[1, 2, 3, 4, 5].map((n) => (
            <polygon key={n} points={points(axes.map(({ at }) => at(RADIUS * n / 5)))} />
          ))}
          {axes.map(({ dimension, at }) => {
            const end = at(RADIUS);
            return <line key={dimension.code} x1={CENTER} y1={CENTER} x2={end.x} y2={end.y} />;
          })}
        </g>
        {complete && (
          <polygon fill={SERIES} fillOpacity={0.18} points={points(axes.flatMap(({ dot }) => dot ? [dot] : []))} />
        )}
        <g stroke={SERIES} strokeWidth={2.4}>
          {axes.map(({ dimension, dot }, index) => {
            const next = axes[(index + 1) % axes.length];
            if (!dot || !next.dot || axes.length < 3) return null;
            return (
              <line key={dimension.code} data-from={dimension.code} data-to={next.dimension.code}
                x1={dot.x} y1={dot.y} x2={next.dot.x} y2={next.dot.y} />
            );
          })}
        </g>
        {axes.map(({ dimension, dot, label }) => (
          <g key={dimension.code}>
            {dot && <circle data-code={dimension.code} cx={dot.x} cy={dot.y} r={4.5} fill={SERIES} />}
            <text textAnchor="middle" x={label.x} y={label.y - 3} fontSize={16} fill="var(--cs-chart-axis-text)">
              {dimension.name}
              <tspan x={label.x} dy={19} fontSize={15} fontWeight={dot ? 600 : 400}>
                {dimension.notObservedReason === "rater_disagreement" && !dot ? "分歧未计分" : dimensionScoreText(dimension)}
              </tspan>
            </text>
          </g>
        ))}
        {empty && (
          <g>
            <rect x={90} y={159} width={180} height={42} rx={8} fill="var(--cs-canvas)" />
            <text x={CENTER} y={186} textAnchor="middle" fontSize={17} fill="var(--cs-chart-axis-text)">暂无可计分的维度</text>
          </g>
        )}
      </svg>
    </div>
  );
}
