/*****************************************************************************
* Program Name    : ae_soc_pt.sas
* Author          : GPT-6 (https://github.com/allensrj/tfl-agent-harness)
* Create Date     : 2026-12-16
* Program Purpose : Generate TEAE incidence by SOC and PT (Safety Population).
* ----------------------------------------------------------------------------
* Implementation Notes:
*   1. Input Datasets & Filtering:
*      - Filter ADSL by SAFFL = 'Y' and join treatment-emergent ADAE records by USUBJID.
*   2. Column Grouping & Denominators:
*      - Column header N counts distinct ADSL subjects by TRT01AN codes 1 and 2 plus pooled Overall.
*   3. Row Variables & Definitions:
*      - Count distinct subjects independently at total, AESOC and nested AEDECOD levels.
*   4. Formatting & Output:
*      - Apply ironclad TFL rounding; export display XPT and render the landscape PDF.
*****************************************************************************/

/* SAFETY: total -> SOC -> PT, independently deduplicated at each level.
   Example order: Overall subject incidence descending, then full SOC/PT text.
   Replace this order if the current Shell/Tracker specifies another one. */
/* 1. Existing uploaded-dataset import. */
libname adam '/work/input_file/Dataset';

/*__COMMON_MACROS__*/

/* 3. Population and analysis filters. */
data work.groups;
  GRP=1; TRTCODE=1; output;
  GRP=2; TRTCODE=2; output;
  GRP=3; TRTCODE=.; output;
run;
%tfl_population(data=adam.adsl,groups=work.groups,flag=SAFFL,trt=TRT01AN,overall=3);

/* 4. ADSL header N. */
%tfl_header;

/* 5. Normalize terms, then construct each hierarchy level separately. */
proc sql;
  create table work.events as
  select a.USUBJID, p.GRP, a.AESOC, a.AEDECOD
  from adam.adae as a inner join work.pop as p on a.USUBJID=p.USUBJID
  where a.TRTEMFL='Y';
quit;
data work.levels;
  length SOC PT $200;
  set work.events;
  LEVEL=0; SOC=''; PT=''; output;
  LEVEL=1;
  SOC=strip(AESOC);
  if missing(AESOC) then SOC='Uncoded';
  PT=''; output;
  LEVEL=2;
  PT=strip(AEDECOD);
  if missing(AEDECOD) then PT='Uncoded';
  output;
  keep LEVEL SOC PT GRP USUBJID;
run;
proc sort data=work.levels out=work.levelsu nodupkey;
  by LEVEL SOC PT GRP USUBJID;
run;
data work.levelsu;
  set work.levelsu;
  ONE=1;
run;
/* MISSING preserves the deliberately blank SOC/PT on subtotal records. */
proc means data=work.levelsu nway missing noprint;
  class LEVEL SOC PT GRP;
  var ONE;
  output out=work.counts(drop=_TYPE_ _FREQ_) sum=NN;
run;
data work.socorder;
  set work.counts;
  if LEVEL=1 and GRP=3;
run;
proc sort data=work.socorder;
  by descending NN SOC;
run;
data work.socorder;
  set work.socorder;
  SOCRANK=_N_;
  keep SOC SOCRANK;
run;
proc sql;
  create table work.detail as
  select c.LEVEL, c.SOC, c.PT, c.NN, s.SOCRANK
  from work.counts as c inner join work.socorder as s on c.SOC=s.SOC
  where c.GRP=3 and c.LEVEL>0;
quit;

/* 6. Build the total row even when no events exist, then attach statistics. */
data work.total;
  length SOC PT $200;
  LEVEL=0; SOC=''; PT=''; SOCRANK=0; NN=0;
run;
data work.rowkeys;
  length SOC PT $200;
  set work.total work.detail;
run;
proc sort data=work.rowkeys;
  by SOCRANK LEVEL descending NN PT;
run;
data work.rows;
  length col0 $200;
  set work.rowkeys;
  ROWID=_N_;
  if LEVEL=0 then col0='At Least One TEAE';
  else if LEVEL=1 then col0=SOC;
  else col0='  '||strip(PT);
run;
proc sql;
  create table work.incidence as
  select r.ROWID, l.GRP, l.USUBJID
  from work.levelsu as l inner join work.rows as r
    on l.LEVEL=r.LEVEL and l.SOC=r.SOC and l.PT=r.PT;
  create table work.cells as
  select r.ROWID, h.GRP, h.DN from work.rows as r, work.header as h;
quit;
%tfl_freq(data=work.incidence,cells=work.cells,out=work.long);
%tfl_final(rows=work.rows,data=work.long);
%tfl_export;
