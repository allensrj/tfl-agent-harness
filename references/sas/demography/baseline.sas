/*****************************************************************************
* Program Name    : baseline.sas
* Author          : GPT-6 (https://github.com/allensrj/tfl-agent-harness)
* Create Date     : 2026-12-16
* Program Purpose : Generate baseline characteristics (Intent-to-Treat Population).
* ----------------------------------------------------------------------------
* Implementation Notes:
*   1. Input Datasets & Filtering:
*      - Filter ADAM.ADSL by ITTFL = 'Y' and join characteristics by USUBJID.
*   2. Column Grouping & Denominators:
*      - Column header N counts distinct ADSL subjects by TRT01PN levels 1 and 2; duplicate each subject into Overall group 3.
*   3. Row Variables & Definitions:
*      - Report SEX frequencies and n, mean (SD), median, quartiles and extrema for AGE and BMIBL.
*   4. Formatting & Output:
*      - Apply ironclad TFL rounding; export display XPT and render the landscape PDF.
*****************************************************************************/

/* DEMOGRAPHY: categorical and continuous baseline characteristics.
   Example mapping: source TRT01PN=1/2, with Overall=3. Adapt the mapping,
   population, variables and complete row frame to the current materials. */

/* 1. Keep the project's existing uploaded-dataset input path. */
libname adam '/work/input_file/Dataset';

/*__COMMON_MACROS__*/

/* 3. Read ADSL, select population, and define ALL display groups. */
data work.groups;
  GRP=1; TRTCODE=1; output;
  GRP=2; TRTCODE=2; output;
  GRP=3; TRTCODE=.; output;
run;
%tfl_population(data=adam.adsl,groups=work.groups,flag=ITTFL,trt=TRT01PN,overall=3);
proc sql;
  create table work.subjects as
  select p.USUBJID, p.GRP, a.SEX, a.AGE, a.BMIBL
  from work.pop as p inner join adam.adsl as a on p.USUBJID=a.USUBJID;
quit;

/* 4. ADSL header N; every group remains present, even if its N is zero. */
%tfl_header;

/* 5a. Fixed category frame; do not discover only observed categories. */
data work.catrows;
  length col0 $200;
  ROWID=11; col0='  Male'; output;
  ROWID=12; col0='  Female'; output;
  ROWID=13; col0='  Missing / Unknown'; output;
run;
data work.categories;
  set work.subjects;
  if SEX='M' then ROWID=11;
  else if SEX='F' then ROWID=12;
  else ROWID=13;
  keep ROWID GRP USUBJID;
run;
proc sql;
  create table work.catcells as
  select r.ROWID, h.GRP, h.DN from work.catrows as r, work.header as h;
quit;
%tfl_freq(data=work.categories,cells=work.catcells,out=work.catlong);

/* 5b. Normalize each original variable to a parameter key and a block. */
data work.continuous;
  set work.subjects;
  PARAMN=1; BLOCK=1; AVAL=AGE; output;
  PARAMN=2; BLOCK=2; AVAL=BMIBL; output;
  keep PARAMN BLOCK GRP USUBJID AVAL;
run;
%tfl_precision(data=work.continuous);
data work.parameters;
  PARAMN=1; BLOCK=1; output;
  PARAMN=2; BLOCK=2; output;
run;
proc sql;
  create table work.statcells as
  select b.BLOCK, h.GRP, coalesce(p.DP,0) as DP
  from work.parameters as b cross join work.header as h
    left join work.prec as p on b.PARAMN=p.PARAMN;
quit;
%tfl_stats(data=work.continuous,cells=work.statcells,out=work.statlong);

/* 6. Row skeleton, statistic order and indentation come from the Shell. */
data work.cathead;
  length col0 $200;
  ROWID=10; col0='Sex - n (%)'; output;
run;
/* Build headings separately: SET must not terminate a row-generating loop. */
data work.statrows;
  length col0 $200;
  do BLOCK=1 to 2;
    ROWID=20+(BLOCK-1)*10;
    if BLOCK=1 then col0='Age (Years)';
    else col0='Baseline Body Mass Index (kg/m2)';
    output;
    do STAT=1 to 6;
      ROWID=20+(BLOCK-1)*10+STAT;
      if STAT=1 then col0='  n';
      else if STAT=2 then col0='  Mean (SD)';
      else if STAT=3 then col0='  Median';
      else if STAT=4 then col0='  P25';
      else if STAT=5 then col0='  P75';
      else col0='  Min, Max';
      output;
    end;
  end;
  keep ROWID col0;
run;
data work.rows;
  set work.cathead work.catrows work.statrows;
run;
data work.statdisplay;
  set work.statlong;
  ROWID=20+(BLOCK-1)*10+STAT;
  keep ROWID GRP VALUE;
run;
data work.long;
  length VALUE $200;
  set work.catlong work.statdisplay;
run;
%tfl_final(rows=work.rows,data=work.long);
%tfl_export;
