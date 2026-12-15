import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart,
  ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis,
} from 'recharts'
import type { ChartData, Heatmap as HeatmapData } from '../types'

const colors = ['#7060d5', '#419b88', '#d6a253', '#698db8', '#b980a8', '#80a565']
const grid = { stroke: '#dce7e7', strokeDasharray: '3 4', vertical: false }
const tick = { fill: '#496271', fontSize: 11 }
export const format = (value: number) => new Intl.NumberFormat(undefined, value !== 0 && (Math.abs(value) < 0.01 || Math.abs(value) >= 1e12) ? { notation: 'scientific', maximumSignificantDigits: 6 } : { maximumFractionDigits: 4 }).format(value)

export function Heatmap({ columns, values }: HeatmapData) {
  if (!columns.length) return <p className="muted">Upload numeric columns to see correlations.</p>
  return <div className="table-wrap heatmap"><table>
    <thead><tr><th scope="col">Column</th>{columns.map(name => <th scope="col" key={name}>{name}</th>)}</tr></thead>
    <tbody>{values.map((row, index) => <tr key={columns[index]}><th scope="row">{columns[index]}</th>
      {row.map((value, col) => <td key={columns[col]} title={`${columns[index]} and ${columns[col]}`}
        style={{ background: value === null ? '#ecf0f1' : value >= 0 ? `rgba(40,150,130,${Math.abs(value) * .62 + .1})` : `rgba(214,109,67,${Math.abs(value) * .62 + .1})` }}>
        {value === null ? '—' : value.toFixed(2)}
      </td>)}
    </tr>)}</tbody>
  </table></div>
}

export function Chart({ data, title }: { data: ChartData; title: string }) {
  const { kind, points = [], x, y, image } = data
  if (kind === 'heatmap') return <Heatmap columns={data.columns ?? []} values={(data.values ?? []) as HeatmapData['values']} />
  if (kind === 'box') return image ? <img className="plot-image" src={image} alt={title} /> : null
  if (!points.length) return <p className="muted">There are no values to chart.</p>
  const measure = y || 'Value'
  const axes = <>
    <CartesianGrid {...grid} />
    <XAxis dataKey="label" tick={tick} minTickGap={20} height={x ? 42 : 30} label={x ? { value: x, position: 'insideBottom', offset: 0, ...tick } : undefined} />
    <YAxis tick={tick} width={58} tickFormatter={format} />
    <Tooltip formatter={(value: number) => format(value)} />
    <Legend verticalAlign="top" align="right" height={28} />
  </>
  const plot = kind === 'pie'
    ? <PieChart><Pie data={points} dataKey="value" nameKey="label" innerRadius="35%" outerRadius="65%">
      {points.map((point, index) => <Cell key={point.label} fill={colors[index % colors.length]} />)}
    </Pie><Tooltip formatter={(value: number) => format(value)} /><Legend /></PieChart>
    : kind === 'scatter'
      ? <ScatterChart><CartesianGrid {...grid} /><XAxis type="number" dataKey="x" name={x} tick={tick} /><YAxis type="number" dataKey="value" name={y} tick={tick} /><Tooltip cursor={{ strokeDasharray: '3 3' }} /><Legend /><Scatter name={`${y} by ${x}`} data={points} fill={colors[0]} /></ScatterChart>
      : kind === 'line'
        ? <LineChart data={points}>{axes}<Line type="monotone" dataKey="value" name={measure} stroke={colors[0]} strokeWidth={2.5} dot={false} isAnimationActive={false} /></LineChart>
        : kind === 'area'
          ? <AreaChart data={points}>{axes}<Area type="monotone" dataKey="value" name={measure} stroke={colors[0]} fill="#e8e4fa" isAnimationActive={false} /></AreaChart>
          : <BarChart data={points}>{axes}<Bar dataKey="value" name={measure} fill={colors[0]} radius={[3, 3, 0, 0]} maxBarSize={64} isAnimationActive={false} /></BarChart>
  return <div className="chart" role="img" aria-label={title}><ResponsiveContainer width="100%" height="100%" minWidth={100} minHeight={150}>{plot}</ResponsiveContainer></div>
}
