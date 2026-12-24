/*****************************************************************************
* Program Name    : ae_summary.sas
* Author          : GPT-6 (https://github.com/allensrj/tfl-agent-harness)
* Create Date     : 2026-12-16
* Program Purpose : Generate TEAE category incidence (Safety Population).
* ----------------------------------------------------------------------------
* Implementation Notes:
*   1. Input Datasets & Filtering:
*      - Filter ADSL by SAFFL = 'Y' and link treatment-emergent ADAE records by USUBJID.
*   2. Column Grouping & Denominators:
*      - Column header N counts distinct ADSL subjects by TRT01AN codes 1 and 2 plus pooled Overall.
*   3. Row Variables & Definitions:
*      - Count distinct subjects by event category using AEREL, AESER and AEOUT.
*   4. Formatting & Output:
*      - Apply ironclad TFL rounding; export display XPT and render the landscape PDF.
*****************************************************************************/

/* SAFETY: subject incidence of selected TEAE categories.
   Example treatment codes and flags must be adapted to the actual schema. */
/* 1. Existing uploaded-dataset import. */
libname adam '/work/input_file/Dataset';

/*__COMMON_MACROS__*/

/* 3. Safety population; no-event subjects remain in the population. */
data work.groups;
  GRP=1; TRTCODE=1; output;
  GRP=2; TRTCODE=2; output;
  GRP=3; TRTCODE=.; output;
run;
%tfl_population(data=adam.adsl,groups=work.groups,flag=SAFFL,trt=TRT01AN,overall=3);

/* 4. ADSL header N and default percentage denominators. */
%tfl_header;

/* 5. Filter ADAE, then count subjects, not event records. */
proc sql;
  create table work.events as
  select a.USUBJID, p.GRP, a.AEREL, a.AESER, a.AEOUT
  from adam.adae as a inner join work.pop as p on a.USUBJID=p.USUBJID
  where a.TRTEMFL='Y';
quit;
data work.rows;
  length col0 $200;
  ROWID=1; col0='At Least One TEAE'; output;
  ROWID=2; col0='At Least One Related TEAE'; output;
  ROWID=3; col0='At Least One Serious TEAE'; output;
  ROWID=4; col0='At Least One Fatal TEAE'; output;
run;
data work.incidence;
  set work.events;
  ROWID=1; output;
  if upcase(AEREL)='RELATED' then do; ROWID=2; output; end;
  if AESER='Y' then do; ROWID=3; output; end;
  if upcase(AEOUT)='FATAL' then do; ROWID=4; output; end;
  keep ROWID GRP USUBJID;
run;
proc sql;
  create table work.cells as
  select r.ROWID, h.GRP, h.DN from work.rows as r, work.header as h;
quit;
%tfl_freq(data=work.incidence,cells=work.cells,out=work.long);

/* 6. Only display strings and header references leave the SAS program. */
%tfl_final(rows=work.rows,data=work.long);
%tfl_export;
