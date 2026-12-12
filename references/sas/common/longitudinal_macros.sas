/* Continuous AVAL / CHG by planned visit, shared by safety and efficacy.
   VISITS must contain SEQ AVISITN VLABEL ISBASE from the actual Shell/catalog.
   POP and HEADER have already been built from ADSL. Each selected subject
   must have at most one observation per parameter/visit/method.
   This is descriptive analysis; it does not replace MMRM/ANCOVA/CMH/MI. */
%macro tfl_longitudinal(domain=, param=, paramlabel=, method=OC,
                        sharedbase=N, mem=finalout, xpt=final.xpt);
  /* 5. Read only the required ADaM parameter, linked to the ADSL population. */
  proc sql;
    create table work.raw as
    select a.USUBJID, p.GRP, a.AVISITN, a.AVAL, a.CHG, a.ABLFL, a.DTYPE
    from adam.&domain as a inner join work.pop as p on a.USUBJID=p.USUBJID
    where a.PARAMCD="&param" and a.ANL01FL='Y';
  quit;
  data work.selected;
    set work.raw;
    %if %upcase(&sharedbase)=Y %then %do;
      if ABLFL='Y' then output;
      else do;
    %end;
    %if %upcase(&method)=LOCF %then %do;
      if DTYPE='LOCF' then output;
    %end;
    %else %do;
      if missing(DTYPE) then output;
    %end;
    %if %upcase(&sharedbase)=Y %then %do;
      end;
    %end;
  run;
  /* Original observed AVAL determines precision, not the derived CHG values
     or each treatment/visit separately. DIGITS can override known metadata. */
  data work.precsource;
    set work.raw;
    if missing(DTYPE);
    PARAMN=1;
    keep PARAMN AVAL;
  run;
  %tfl_precision(data=work.precsource);
  data work.blocks;
    set work.visits;
    PARAMN=1;
    KIND=1; BLOCK=SEQ*2+1; output;
    if ISBASE=0 then do;
      KIND=2; BLOCK=SEQ*2+2; output;
    end;
  run;
  proc sql;
    create table work.preana as
    select r.USUBJID, r.GRP, r.AVAL as OBS, r.CHG, b.BLOCK, b.KIND
    from work.selected as r inner join work.blocks as b on r.AVISITN=b.AVISITN;
    create table work.statcells as
    select b.BLOCK, h.GRP, coalesce(p.DP,0) as DP
    from work.blocks as b cross join work.header as h
      left join work.prec as p on b.PARAMN=p.PARAMN;
  quit;
  data work.analysis;
    set work.preana;
    if KIND=1 then AVAL=OBS;
    else AVAL=CHG;
    keep BLOCK GRP USUBJID AVAL;
  run;
  %tfl_stats(data=work.analysis,cells=work.statcells,out=work.statlong);

  /* 6. Keep the full planned visit/statistic skeleton, including n=0 cells. */
  data work.rows;
    length col0 col1 $200;
    set work.blocks;
    if SEQ=1 and KIND=1 then col0="&paramlabel";
    else col0='';
    col1=VLABEL;
    if KIND=2 then col1=strip(VLABEL)||' Change from Baseline';
    STAT=0; ROWID=BLOCK*10; output;
    col0='';
    do STAT=1 to 6;
      ROWID=BLOCK*10+STAT;
      if STAT=1 then col1='  n';
      else if STAT=2 then col1='  Mean (SD)';
      else if STAT=3 then col1='  Median';
      else if STAT=4 then col1='  P25';
      else if STAT=5 then col1='  P75';
      else col1='  Min, Max';
      output;
    end;
    keep ROWID BLOCK STAT col0 col1;
  run;
  proc sql;
    create table work.long as
    select r.ROWID, s.GRP, s.VALUE
    from work.rows as r inner join work.statlong as s
      on r.BLOCK=s.BLOCK and r.STAT=s.STAT;
  quit;
  %tfl_final(rows=work.rows,data=work.long,start=2);
  %tfl_export(mem=&mem,xpt=&xpt);
%mend;
