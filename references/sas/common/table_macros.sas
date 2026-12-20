/* Shared table macros. Inline these definitions after the input LIBNAME.
   Core macros: TFL_FREQ and TFL_STATS. No external %INCLUDE is needed.
   Internal scratch datasets use the _tf prefix and are overwritten per call. */

/* Population: GROUPS contains GRP (display order) and TRTCODE (source value).
   The Overall row has missing TRTCODE and GRP=&overall. ADSL is subject-level.
   Confirm that the mapping covers every treatment required by the Shell. */
%macro tfl_population(data=, groups=, flag=, trt=, overall=3, out=work.pop);
  proc sql;
    create table work._tf_pop as
    select a.USUBJID, g.GRP
    from &data as a left join &groups as g on a.&trt=g.TRTCODE
    where a.&flag='Y' and not missing(a.USUBJID)
      and not missing(a.&trt);
  quit;
  proc sort data=work._tf_pop nodupkey;
    by USUBJID GRP;
  run;
  data &out;
    set work._tf_pop;
    retain _TF_WARNED 0;
    if missing(GRP) then do;
      if not _TF_WARNED then put 'WARNING: TFL_UNMAPPED_TREATMENT check GROUPS mapping';
      _TF_WARNED=1;
      delete;
    end;
    output;
    GRP=&overall;
    output;
    keep USUBJID GRP;
  run;
%mend;

/* Header N always comes from the selected ADSL population, including subjects
   without records in ADAE / ADLB / ADVS / efficacy datasets. */
%macro tfl_header(pop=work.pop, groups=work.groups, out=work.header);
  proc sort data=&pop out=work._tf_pu nodupkey;
    by GRP USUBJID;
  run;
  proc freq data=work._tf_pu noprint;
    tables GRP / out=work._tf_dn;
  run;
  proc sql;
    create table &out as
    select g.GRP, coalesce(d.COUNT,0) as DN
    from &groups as g left join work._tf_dn as d on g.GRP=d.GRP
    order by g.GRP;
  quit;
%mend;

/* Infer one precision per PARAMN across all treatments/visits from ORIGINAL
   analysis values, before stacking CHG or rounding. DIGITS overrides AUTO
   when the source specification preserves precision lost in numeric storage.
   DATA: PARAMN plus VAR. OUT: PARAMN DP. Empty keys are completed by the caller. */
%macro tfl_precision(data=, var=AVAL, out=work.prec, digits=AUTO);
  data work._tf_dp;
    set &data;
    if not missing(&var);
    %if %upcase(&digits)=AUTO %then %do;
      /* Avoid BEST32 exposing floating-point tails such as 120.120000... .
         Only ignore rounding noise at approximately two machine epsilons;
         do not use a broad absolute tolerance that erases tiny real values. */
      DP=3;
      do _TF_D=0 to 3;
        _TF_R=round(&var,10**(-_TF_D));
        _TF_TOL=max(abs(&var),abs(_TF_R))*4.440892098500626E-16;
        if abs(&var-_TF_R)<=_TF_TOL then do;
          DP=_TF_D;
          leave;
        end;
      end;
    %end;
    %else %do;
      DP=&digits;
    %end;
    DP=min(3,max(0,DP));
    keep PARAMN DP;
  run;
  proc means data=work._tf_dp nway noprint;
    class PARAMN;
    var DP;
    output out=&out(drop=_TYPE_ _FREQ_) max=DP;
  run;
%mend;

/* DATA-step numeric formatter: round for DISPLAY only; retain trailing zeros.
   All work/display strings are $200. */
%macro _tfl_num(value=, dp=, out=);
  if missing(&value) then &out='NE';
  else do;
    _TF_R=round(&value,10**(-(&dp)));
    if _TF_R=0 then _TF_R=0;
    _TF_FMT=cats('32.',strip(put(&dp,best12.)));
    &out=strip(putn(_TF_R,_TF_FMT));
  end;
%mend;

/* DATA-step formatters. The output variable must be character. */
%macro _tfl_pct(n=, dn=, out=);
  if missing(&n) or &n<0 or &n ne int(&n)
      or (not missing(&dn) and (&dn<&n or &dn ne int(&dn))) then do;
    put 'ERROR: TFL_INVALID_COUNT expected integer 0 <= n <= N';
    &out='INVALID';
  end;
  else if missing(&dn) or &dn=0 then &out='(NE)';
  else if &n=0 then &out='';
  else if &n=&dn then &out='(100)';
  else if 1000*&n<&dn then &out='(<0.1)';
  else if 1000*&n>999*&dn then &out='(>99.9)';
  else do;
    _TF_TENTHS=floor((2000*&n+&dn)/(2*&dn));
    &out=cats('(',put(_TF_TENTHS/10,5.1),')');
  end;
%mend;

%macro _tfl_pval(value=, out=);
  if missing(&value) then &out='NE';
  else if &value<0 or &value>1 then do;
    put 'ERROR: TFL_INVALID_PVALUE expected 0 <= p <= 1';
    &out='INVALID';
  end;
  else if &value<0.0001 then &out='<0.0001';
  else do;
    %_tfl_num(value=&value,dp=4,out=&out);
  end;
%mend;

%macro _tfl_ratio(value=, out=);
  %_tfl_num(value=&value,dp=2,out=&out);
%mend;

/* FREQUENCY / PERCENTAGE
   DATA: ROWID GRP USUBJID, one or more records per subject/category.
   CELLS: ROWID GRP DN, a COMPLETE row-by-treatment grid (including zeros).
   DN is supplied explicitly: ADSL N by default, or a specified row-specific
   evaluable N1. This macro never substitutes an event count for a subject N.
   OUT: ROWID GRP VALUE.
   A zero denominator requires zero subjects and prints 0 (NE). */
%macro tfl_freq(data=, cells=, out=);
  proc sort data=&data out=work._tf_fu nodupkey;
    by ROWID GRP USUBJID;
  run;
  data work._tf_fu;
    set work._tf_fu;
    if not missing(USUBJID);
    ONE=1;
  run;
  proc means data=work._tf_fu nway noprint;
    class ROWID GRP;
    var ONE;
    output out=work._tf_fn(drop=_TYPE_ _FREQ_) sum=NN;
  run;
  proc sql;
    create table work._tf_fg as
    select c.ROWID, c.GRP, c.DN, coalesce(s.NN,0) as NN
    from &cells as c left join work._tf_fn as s
      on c.ROWID=s.ROWID and c.GRP=s.GRP;
  quit;
  data &out;
    length VALUE _TF_FMT _TF_PCT $200;
    set work._tf_fg;
    VALUE=strip(put(NN,best32.));
    %_tfl_pct(n=NN,dn=DN,out=_TF_PCT);
    VALUE=catx(' ',VALUE,_TF_PCT);
    keep ROWID GRP VALUE;
  run;
%mend;

/* CONTINUOUS STATISTICS
   DATA: BLOCK GRP AVAL; one analysis observation per subject per cell.
   CELLS: BLOCK GRP DP, a COMPLETE block-by-treatment grid.
   STAT: 1=n, 2=Mean(SD), 3=Median, 4=P25, 5=P75, 6=Min,Max.
   Keep only the statistics required by the Shell when joining the row frame.
   DP is shared across treatment/visit cells for the same original parameter.
   N=0 => n='0', other stats='NE'; N=1 => mean (NE), sample SD is undefined. */
%macro tfl_stats(data=, cells=, out=);
  /* OpenSAS rejects QNTLDEF=. The unweighted Q1/Q3 results below are tested
     against the SAS definition-5 order-statistic formula; other definitions
     need a separately verified implementation. */
  proc means data=&data nway noprint;
    class BLOCK GRP;
    var AVAL;
    output out=work._tf_st(drop=_TYPE_ _FREQ_)
      n=NN mean=MN std=SD median=MD q1=Q1 q3=Q3 min=LO max=HI;
  run;
  proc sql;
    create table work._tf_sg as
    select c.BLOCK, c.GRP, c.DP, coalesce(s.NN,0) as NN,
      s.MN, s.SD, s.MD, s.Q1, s.Q3, s.LO, s.HI
    from &cells as c left join work._tf_st as s
      on c.BLOCK=s.BLOCK and c.GRP=s.GRP;
  quit;
  data &out;
    length VALUE _TF_FMT _TF_MN _TF_SD _TF_LO _TF_HI $200;
    set work._tf_sg;
    DP=min(3,max(0,DP));
    STAT=1; VALUE=strip(put(NN,best32.)); output;
    STAT=2;
    VALUE='NE';
    if NN>0 then do;
      %_tfl_num(value=MN,dp=DP+1,out=_TF_MN);
      _TF_SD='NE';
      if NN>1 then do;
        %_tfl_num(value=SD,dp=DP+1,out=_TF_SD);
      end;
      VALUE=strip(_TF_MN)||' ('||strip(_TF_SD)||')';
    end;
    output;
    STAT=3; %_tfl_num(value=MD,dp=DP+1,out=VALUE); output;
    STAT=4; %_tfl_num(value=Q1,dp=DP+1,out=VALUE); output;
    STAT=5; %_tfl_num(value=Q3,dp=DP+1,out=VALUE); output;
    STAT=6;
    VALUE='NE';
    if NN>0 then do;
      %_tfl_num(value=LO,dp=DP,out=_TF_LO);
      %_tfl_num(value=HI,dp=DP,out=_TF_HI);
      VALUE=strip(_TF_LO)||', '||strip(_TF_HI);
    end;
    output;
    keep BLOCK GRP STAT VALUE;
  run;
%mend;

/* Assemble the final DISPLAY dataset. ROWS: ROWID COL0 [COL1 ...].
   DATA: ROWID GRP VALUE, unique per cell. START is the first statistic column.
   All display columns are $200. Only the N1...Nncols header references remain
   as auxiliary variables; row order is physical, scratch IDs are removed. */
%macro tfl_final(rows=, data=, den=work.header, out=work.final, ncols=3, start=1);
  %local _last _i;
  %let _last=%eval(&start+&ncols-1);
  proc sort data=&data out=work._tf_long;
    by ROWID GRP;
  run;
  proc transpose data=work._tf_long out=work._tf_wide(drop=_NAME_) prefix=V;
    by ROWID;
    id GRP;
    var VALUE;
  run;
  proc transpose data=&den out=work._tf_hw(drop=_NAME_) prefix=N;
    id GRP;
    var DN;
  run;
  proc sql;
    create table work._tf_hr as
    select r.ROWID %do _i=1 %to &ncols; , d.N&_i %end;
    from &rows as r, work._tf_hw as d
    order by r.ROWID;
  quit;
  proc sort data=&rows out=work._tf_rows;
    by ROWID;
  run;
  data &out;
    length col0-col&_last $200;
    retain col0-col&_last;
    merge work._tf_rows work._tf_wide work._tf_hr;
    by ROWID;
    array _TF_OUT{&ncols} col&start-col&_last;
    array _TF_IN{&ncols} $200 V1-V&ncols;
    do _TF_I=1 to &ncols;
      _TF_OUT{_TF_I}=_TF_IN{_TF_I};
    end;
    keep col0-col&_last N1-N&ncols;
  run;
%mend;

/* Each output must use its own 1-8 character LIBREF in a multi-report job. */
%macro tfl_export(data=work.final, mem=finalout, xpt=final.xpt);
  libname &mem xport "/work/output/data/&xpt";
  data &mem..final;
    set &data;
  run;
%mend;
