import { useEffect, useMemo, useState } from 'react';
import {
  DataTable,
  Dropdown,
  InlineNotification,
  Pagination,
  SkeletonText,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableHeader,
  TableRow,
  TableToolbar,
  TableToolbarContent,
  TableToolbarSearch,
  Tag,
} from '@carbon/react';

const HEADERS = [
  { key: 'nickname', header: 'Server' },
  { key: 'mtm', header: 'Type-Model' },
  { key: 'generation', header: 'Generation' },
  { key: 'sockets', header: 'Sockets' },
  { key: 'cores', header: 'Cores' },
  { key: 'ghz', header: 'GHz' },
  { key: 'rperf', header: 'rPerf (AIX)' },
  { key: 'rperf_per_core', header: 'rPerf / Core' },
  { key: 'rperf_smt', header: 'SMT' },
  { key: 'cpw_total', header: 'CPW (IBM i)' },
  { key: 'cpw_per_core', header: 'CPW / Core' },
  { key: 'comment', header: 'Notes', isSortable: false },
];

const GENERATION_OPTIONS = [
  { id: 'all', label: 'All Generations' },
  { id: '11', label: 'POWER11' },
  { id: '10', label: 'POWER10' },
  { id: '9', label: 'POWER9' },
  { id: '8', label: 'POWER8' },
  { id: '7', label: 'POWER7 / 7+' },
  { id: '6', label: 'POWER6 / 6+' },
  { id: '5', label: 'POWER5 / 5+' },
  { id: '4', label: 'POWER4 / 4+' },
  { id: 'legacy', label: 'Pre-POWER4 / Legacy' },
];

const WORKLOAD_OPTIONS = [
  { id: 'all', label: 'All Workloads (rPerf & CPW)' },
  { id: 'rperf', label: 'AIX / Linux (has rPerf)' },
  { id: 'cpw', label: 'IBM i (has CPW)' },
];

function fmtNum(val, decimals = 1) {
  if (val === null || val === undefined) return '-';
  return Number(val).toLocaleString(undefined, {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function renderCell(cell) {
  const { value, info } = cell;
  if (info.header === 'generation') {
    return value ? <Tag type="blue" size="sm">{value}</Tag> : <Tag type="cool-gray" size="sm">Legacy</Tag>;
  }
  if (info.header === 'rperf') {
    return value !== null ? <strong>{fmtNum(value, 1)}</strong> : '-';
  }
  if (info.header === 'rperf_per_core') {
    return value !== null ? fmtNum(value, 2) : '-';
  }
  if (info.header === 'rperf_smt') {
    return value ? `SMT${value}` : '-';
  }
  if (info.header === 'cpw_total') {
    if (value === null || value === undefined) return '-';
    return (
      <span>
        <strong>{fmtNum(value, 0)}</strong>
        {cell.row?.is_partitioned && <span title="Partition-limited estimate"> *</span>}
      </span>
    );
  }
  if (info.header === 'cpw_per_core') {
    return value !== null ? fmtNum(value, 1) : '-';
  }
  if (info.header === 'comment') {
    return <span className="perf-comment-cell">{value || '-'}</span>;
  }
  return value ?? '-';
}

export default function PerformancePage() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [search, setSearch] = useState('');
  const [genFilter, setGenFilter] = useState('all');
  const [workloadFilter, setWorkloadFilter] = useState('all');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);

  useEffect(() => {
    const controller = new AbortController();
    fetch('/api/performance/table', { signal: controller.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((res) => setData(res))
      .catch((e) => {
        if (e.name !== 'AbortError') setError(e.message);
      });
    return () => controller.abort();
  }, []);

  const filteredConfigs = useMemo(() => {
    if (!data?.configs) return [];
    return data.configs.filter((c) => {
      // Generation filter
      if (genFilter !== 'all') {
        if (genFilter === 'legacy') {
          if (c.gen !== null && c.gen !== undefined && c.gen >= 4) return false;
        } else if (String(c.gen) !== genFilter) {
          return false;
        }
      }
      // Workload filter
      if (workloadFilter === 'rperf' && (c.rperf === null || c.rperf === undefined)) {
        return false;
      }
      if (workloadFilter === 'cpw' && (c.cpw_total === null || c.cpw_total === undefined)) {
        return false;
      }
      // Text search
      if (search.trim()) {
        const q = search.toLowerCase();
        const matchNick = (c.nickname || '').toLowerCase().includes(q);
        const matchMtm = (c.mtm || '').toLowerCase().includes(q);
        const matchArch = (c.arch || '').toLowerCase().includes(q);
        const matchComment = (c.comment || '').toLowerCase().includes(q);
        if (!matchNick && !matchMtm && !matchArch && !matchComment) return false;
      }
      return true;
    });
  }, [data, genFilter, workloadFilter, search]);

  const rows = useMemo(() => {
    return filteredConfigs.map((c, idx) => ({
      id: `${c.mtm}-${c.cores}-${c.ghz || '0'}-${idx}`,
      nickname: c.nickname,
      mtm: c.mtm,
      generation: c.gen ? `POWER${c.gen}` : (c.arch || 'Legacy'),
      sockets: c.sockets ?? '-',
      cores: c.cores,
      ghz: c.ghz || '-',
      rperf: c.rperf,
      rperf_per_core: c.rperf_per_core,
      rperf_smt: c.rperf_smt,
      cpw_total: c.cpw_total,
      cpw_per_core: c.cpw_per_core,
      comment: c.comment,
      is_partitioned: c.is_partitioned,
    }));
  }, [filteredConfigs]);

  const pagedRows = useMemo(() => {
    const start = (page - 1) * pageSize;
    return rows.slice(start, start + pageSize);
  }, [rows, page, pageSize]);

  if (error) {
    return (
      <InlineNotification
        kind="error"
        title="Could not load performance benchmark data."
        subtitle={error}
        hideCloseButton
      />
    );
  }

  if (!data) return <SkeletonText paragraph lineCount={10} />;

  return (
    <div className="perf-page-container">
      <div className="perf-header-banner">
        <h2>IBM Power Performance Benchmarks</h2>
        <p className="perf-source-note">
          {data.credit || 'Consolidated performance benchmark data compiled and supplied by Stuart Cunliffe (IBM).'}
        </p>
        <p className="perf-source-details">
          Source: {data.source} ({data.version}) &mdash; {data.count} server configurations catalogued.
        </p>
      </div>

      <div className="perf-filter-bar">
        <div className="perf-filter-item">
          <Dropdown
            id="gen-filter"
            titleText="Generation"
            label="Generation"
            items={GENERATION_OPTIONS}
            itemToString={(item) => (item ? item.label : '')}
            selectedItem={GENERATION_OPTIONS.find((g) => g.id === genFilter)}
            onChange={({ selectedItem }) => {
              setGenFilter(selectedItem.id);
              setPage(1);
            }}
            size="md"
          />
        </div>
        <div className="perf-filter-item">
          <Dropdown
            id="workload-filter"
            titleText="Workload / Metric"
            label="Workload"
            items={WORKLOAD_OPTIONS}
            itemToString={(item) => (item ? item.label : '')}
            selectedItem={WORKLOAD_OPTIONS.find((w) => w.id === workloadFilter)}
            onChange={({ selectedItem }) => {
              setWorkloadFilter(selectedItem.id);
              setPage(1);
            }}
            size="md"
          />
        </div>
      </div>

      <DataTable rows={pagedRows} headers={HEADERS} isSortable>
        {({ rows: tableRows, headers, getHeaderProps, getRowProps, getTableProps }) => (
          <TableContainer
            title="Consolidated rPerf & CPW Database"
            description={`Showing ${filteredConfigs.length} configurations matching your filter.`}
          >
            <TableToolbar>
              <TableToolbarContent>
                <TableToolbarSearch
                  persistent
                  placeholder="Search model (e.g. S924, E1080), MTM, architecture..."
                  value={search}
                  onChange={(e) => {
                    setSearch(e.target.value);
                    setPage(1);
                  }}
                />
              </TableToolbarContent>
            </TableToolbar>
            <Table {...getTableProps()}>
              <TableHead>
                <TableRow>
                  {headers.map((header) => {
                    const { key, ...props } = getHeaderProps({ header });
                    return (
                      <TableHeader key={key} {...props}>
                        {header.header}
                      </TableHeader>
                    );
                  })}
                </TableRow>
              </TableHead>
              <TableBody>
                {tableRows.map((row) => {
                  const { key, ...props } = getRowProps({ row });
                  const original = pagedRows.find((r) => r.id === row.id);
                  return (
                    <TableRow key={key} {...props}>
                      {row.cells.map((cell) => (
                        <TableCell key={cell.id}>
                          {renderCell({ ...cell, row: original })}
                        </TableCell>
                      ))}
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableContainer>
        )}
      </DataTable>

      <Pagination
        backwardText="Previous page"
        forwardText="Next page"
        itemsPerPageText="Rows per page:"
        page={page}
        pageNumberText="Page Number"
        pageSize={pageSize}
        pageSizes={[15, 25, 50, 100]}
        totalItems={filteredConfigs.length}
        onChange={({ page: newPage, pageSize: newSize }) => {
          setPage(newPage);
          setPageSize(newSize);
        }}
      />

      <div className="perf-footer-notes">
        <p>
          <strong>* CPW partition note:</strong> On certain models (such as S1022, S1122), one IBM i LPAR is limited to 4 cores. Total server CPW is estimated assuming workload is distributed across multiple partitions.
        </p>
        <p>
          <strong>rPerf:</strong> Quoted at native top SMT mode for each generation (e.g. SMT8 on POWER8/9/10/11; SMT4 on POWER7; SMT2 on POWER5/6; SMT1 on older).
        </p>
      </div>
    </div>
  );
}
