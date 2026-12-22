/* Auto-preloaded SAS helper macros for OpenSAS 0.9.1 (mirrors R/tfl_io.R).
   Loaded automatically by SAS/bootstrap.sas before /work/job/program.sas.
   Do not %include this file; user programs may call these macros directly
   or override any macro definition if custom behavior is required. */

/* Population: GROUPS contains GRP (display order) and TRTCODE (source value).
   The Overall row has missing TRTCODE and GRP=&overall. ADSL is subject-level. */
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

/* Header N always comes from the selected ADSL population. */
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
   observed analysis values ONLY (NEVER pass stacked CHG/PCHG records, whose
   floating-point subtraction tails can spuriously inflate d). Cap d at 3. */
%macro tfl_precision(data=, var=AVAL, out=work.prec, digits=AUTO);
  data work._tf_dp;
    set &data;
    if not missing(&var);
    %if %upcase(&digits)=AUTO %then %do;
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

/* Zero-temp-char DATA-step formatters (caller must declare &out LENGTH >= $40).
   Round half away from zero at display time, retain trailing zeros, suppress -0.0. */
%macro tfl_fmt_num(value=, dp=, out=);
  if missing(&value) then &out='NE';
  else do;
    _TF_R=round(&value,10**(-(&dp)));
    if _TF_R=0 then _TF_R=0;
    &out=strip(putn(_TF_R,cats('32.',strip(put(&dp,best12.)))));
  end;
%mend;

%macro _tfl_num(value=, dp=, out=);
  %tfl_fmt_num(value=&value,dp=&dp,out=&out);
%mend;

%macro tfl_fmt_pct(n=, dn=, out=);
  if missing(&n) or &n<0 or &n ne int(&n)
      or (not missing(&dn) and (&dn<&n or &dn ne int(&dn))) then do;
    if missing(&n) then
      put "ERROR: TFL_INVALID_COUNT out=&out reason=missing_n (expected integer 0 <= n <= N)";
    else if &n<0 or &n ne int(&n) then
      put "ERROR: TFL_INVALID_COUNT out=&out reason=negative_or_nonint_n (expected integer 0 <= n <= N)";
    else if not missing(&dn) and &dn ne int(&dn) then
      put "ERROR: TFL_INVALID_COUNT out=&out reason=nonint_dn (expected integer 0 <= n <= N)";
    else
      put "ERROR: TFL_INVALID_COUNT out=&out reason=n_exceeds_dn (expected integer 0 <= n <= N)";
    &out='INVALID';
  end;
  else if missing(&dn) or &dn=0 then &out='(NE)';
  else if &n=0 then &out='';
  else if &n=&dn then &out='(100)';
  else if 1000*&n<&dn then &out='(<0.1)';
  else if 1000*&n>999*&dn then &out='(>99.9)';
  else &out='('||strip(put(floor((2000*&n+&dn)/(2*&dn))/10,5.1))||')';
%mend;

%macro _tfl_pct(n=, dn=, out=);
  %tfl_fmt_pct(n=&n,dn=&dn,out=&out);
%mend;

/* Format n (%) with exact single space before '(' and ironclad boundary rules. */
%macro tfl_fmt_npct(n=, dn=, out=);
  %tfl_fmt_pct(n=&n,dn=&dn,out=&out);
  &out=catx(' ',strip(put(&n,best32.)),&out);
%mend;

%macro tfl_fmt_npct_e(n=, dn=, e=, out=);
  %tfl_fmt_npct(n=&n,dn=&dn,out=&out);
  if missing(&e) or &e ne int(&e) or &e<&n or (&n=0 and &e ne 0) then do;
    if missing(&e) then
      put "ERROR: TFL_INVALID_EVENT_COUNT out=&out reason=missing_e (check events and subjects)";
    else if &e ne int(&e) then
      put "ERROR: TFL_INVALID_EVENT_COUNT out=&out reason=nonint_e (check events and subjects)";
    else if &n=0 and &e ne 0 then
      put "ERROR: TFL_INVALID_EVENT_COUNT out=&out reason=nonzero_e_when_n_zero (check events and subjects)";
    else
      put "ERROR: TFL_INVALID_EVENT_COUNT out=&out reason=e_lt_n (check events and subjects)";
    &out='INVALID';
  end;
  else &out=strip(&out)||' ['||strip(put(&e,best32.))||']';
%mend;

%macro tfl_fmt_ratio_npct(n=, dn=, out=);
  %tfl_fmt_pct(n=&n,dn=&dn,out=&out);
  &out=catx(' ',strip(put(&n,best32.))||'/'||strip(put(&dn,best32.)),&out);
%mend;

/* Format Mean (SD) at dp+1 decimals (dp = original precision d in 0..3).
   nn=0 -> 'NE'; nn=1 -> '<mean> (NE)'; nn>1 -> '<mean> (<sd>)'. */
%macro tfl_fmt_meansd(nn=, mean=, sd=, dp=, out=);
  if missing(&nn) or &nn<=0 or missing(&mean) then &out='NE';
  else do;
    _TF_R1=round(&mean,10**(-((&dp)+1)));
    if _TF_R1=0 then _TF_R1=0;
    if &nn<=1 or missing(&sd) then
      &out=strip(putn(_TF_R1,cats('32.',strip(put((&dp)+1,best12.)))))||' (NE)';
    else do;
      _TF_R2=round(&sd,10**(-((&dp)+1)));
      if _TF_R2=0 then _TF_R2=0;
      &out=strip(putn(_TF_R1,cats('32.',strip(put((&dp)+1,best12.)))))||' ('||strip(putn(_TF_R2,cats('32.',strip(put((&dp)+1,best12.)))))||')';
    end;
  end;
%mend;

/* Format Min, Max at dp decimals (dp = original precision d in 0..3). */
%macro tfl_fmt_minmax(nn=, min=, max=, dp=, out=);
  if missing(&nn) or &nn<=0 or missing(&min) or missing(&max) then &out='NE';
  else do;
    _TF_R1=round(&min,10**(-(&dp)));
    if _TF_R1=0 then _TF_R1=0;
    _TF_R2=round(&max,10**(-(&dp)));
    if _TF_R2=0 then _TF_R2=0;
    &out=strip(putn(_TF_R1,cats('32.',strip(put(&dp,best12.)))))||', '||strip(putn(_TF_R2,cats('32.',strip(put(&dp,best12.)))));
  end;
%mend;

%macro tfl_fmt_pval(value=, out=);
  if missing(&value) then &out='NE';
  else if &value<0 or &value>1 then do;
    put 'ERROR: TFL_INVALID_PVALUE expected 0 <= p <= 1';
    &out='INVALID';
  end;
  else if &value<0.0001 then &out='<0.0001';
  else do;
    %tfl_fmt_num(value=&value,dp=4,out=&out);
  end;
%mend;

%macro _tfl_pval(value=, out=);
  %tfl_fmt_pval(value=&value,out=&out);
%mend;

%macro tfl_fmt_ratio(value=, out=);
  %tfl_fmt_num(value=&value,dp=2,out=&out);
%mend;

%macro _tfl_ratio(value=, out=);
  %tfl_fmt_ratio(value=&value,out=&out);
%mend;

/* FREQUENCY / PERCENTAGE
   DATA: ROWID GRP USUBJID; CELLS: ROWID GRP DN; OUT: ROWID GRP VALUE. */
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
    length VALUE $200;
    set work._tf_fg;
    %tfl_fmt_npct(n=NN,dn=DN,out=VALUE);
    keep ROWID GRP VALUE;
  run;
%mend;

/* CONTINUOUS STATISTICS
   DATA: BLOCK GRP AVAL; CELLS: BLOCK GRP DP;
   STAT: 1=n, 2=Mean(SD), 3=Median, 4=P25, 5=P75, 6=Min,Max. */
%macro tfl_stats(data=, cells=, out=);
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
    length VALUE $200;
    set work._tf_sg;
    DP=min(3,max(0,DP));
    STAT=1; VALUE=strip(put(NN,best32.)); output;
    STAT=2; %tfl_fmt_meansd(nn=NN,mean=MN,sd=SD,dp=DP,out=VALUE); output;
    STAT=3; if NN>0 then do; %tfl_fmt_num(value=MD,dp=DP+1,out=VALUE); end; else VALUE='NE'; output;
    STAT=4; if NN>0 then do; %tfl_fmt_num(value=Q1,dp=DP+1,out=VALUE); end; else VALUE='NE'; output;
    STAT=5; if NN>0 then do; %tfl_fmt_num(value=Q3,dp=DP+1,out=VALUE); end; else VALUE='NE'; output;
    STAT=6; %tfl_fmt_minmax(nn=NN,min=LO,max=HI,dp=DP,out=VALUE); output;
    keep BLOCK GRP STAT VALUE;
  run;
%mend;

/* Assemble the final DISPLAY dataset. ROWS: ROWID COL0 [COL1 ...].
   DATA: ROWID GRP VALUE, unique per cell. START is the first statistic column. */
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
