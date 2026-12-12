/* Table 14.2.1 - Observed and Change from Baseline for ADAS-Cog(11) scores over Time
   by Planned Treatment and Overall, Efficacy Population (EFFFL='Y')
   Example-specific shared-baseline convention (requires current analysis_decisions):
     OC   : baseline record ABLFL='Y'; post-baseline ANL01FL='Y' and DTYPE missing
     LOCF : baseline record ABLFL='Y' (shared observed baseline); post-baseline DTYPE='LOCF'
   ACTOT and ACITM01-ACITM14 are produced separately for each method (30 outputs).
   CHG = ADADAS.CHG (derived as AVAL-BASE when missing).
   Statistics: n = distinct USUBJID with non-missing value; Mean (SD) with SD (n-1);
   Median; Min, Max. Mean/Median 1 decimal, SD 2 decimals.
   Header N = ADSL subjects with EFFFL='Y' by TRT01P (overall = sum). */

libname din '/work/input_file/Dataset';

data work.adadas;
  set din.adadas;
run;

data work.adsl;
  set din.adsl;
run;

/* ---- header N denominators from ADSL (EFFFL='Y') ---- */
data work.pop;
  set work.adsl;
  where EFFFL='Y';
  if TRT01PN=0 then GRPC=1;
  else if TRT01PN=54 then GRPC=2;
  else if TRT01PN=81 then GRPC=3;
  else delete;
  keep USUBJID GRPC;
run;

proc sort data=work.pop out=work.pop_u nodupkey;
  by GRPC USUBJID;
run;

proc freq data=work.pop_u noprint;
  tables GRPC / out=work.den1;
run;

data work.denall;
  retain TOT 0;
  set work.den1(keep=GRPC COUNT) end=eof;
  TOT=TOT+COUNT;
  if eof;
  GRPC=4;
  COUNT=TOT;
  keep GRPC COUNT;
run;

data work.den2;
  set work.den1(keep=GRPC COUNT) work.denall;
run;

data work.den3;
  length GID $4;
  set work.den2;
  GID='G'||strip(put(GRPC,best12.));
  keep GID COUNT;
run;

proc sort data=work.den3;
  by GID;
run;

proc transpose data=work.den3 out=work.denw(drop=_NAME_);
  id GID;
  var COUNT;
run;

data work.denc;
  set work.denw;
  NPL=G1;
  NLOW=G2;
  NHIGH=G3;
  NALL=G4;
  keep NPL NLOW NHIGH NALL;
run;

%macro mkrep(pc=,mt=,xpt=,mem=);

data work.ana;
  set work.adadas;
  where EFFFL='Y' and PARAMCD="&pc" and AVISIT in ('Baseline','Week 8','Week 16','Week 24');
  if TRTPN=0 then GRPC=1;
  else if TRTPN=54 then GRPC=2;
  else if TRTPN=81 then GRPC=3;
  else delete;
  if ABLFL='Y' then SEL=1;
  else if "&mt"='OC' and ANL01FL='Y' and missing(DTYPE) then SEL=1;
  else if "&mt"='LOCF' and DTYPE='LOCF' then SEL=1;
  else SEL=0;
  if SEL=0 then delete;
  CHGX=CHG;
  if missing(CHGX) and not missing(AVAL) and not missing(BASE) then CHGX=AVAL-BASE;
  keep USUBJID GRPC PARAMCD PARAM AVISIT ABLFL AVAL CHGX;
run;

data work.pname;
  length PLABEL $120;
  set work.ana(keep=PARAMCD PARAM);
  if PARAMCD='ACTOT' then PLABEL='ADAS-Cog(11) Total Score';
  else PLABEL=PARAM;
  keep PLABEL;
run;

proc sort data=work.pname nodupkey;
  by PLABEL;
run;

data work.pconst;
  set work.pname;
  set work.denc;
run;

/* long: one analysis value per group/block/subject */
data work.long;
  set work.ana;
  if ABLFL='Y' then do;
    BLK=1;
    VAL=AVAL;
    output;
  end;
  else if AVISIT='Week 8' then do;
    BLK=2;
    VAL=AVAL;
    output;
    BLK=3;
    VAL=CHGX;
    output;
  end;
  else if AVISIT='Week 16' then do;
    BLK=4;
    VAL=AVAL;
    output;
    BLK=5;
    VAL=CHGX;
    output;
  end;
  else if AVISIT='Week 24' then do;
    BLK=6;
    VAL=AVAL;
    output;
    BLK=7;
    VAL=CHGX;
    output;
  end;
  keep GRPC BLK USUBJID VAL;
run;

data work.long2;
  set work.long;
  if missing(VAL) then delete;
  output;
  GRPC=4;
  output;
run;

proc sort data=work.long2 out=work.longu nodupkey;
  by GRPC BLK USUBJID;
run;

proc means data=work.longu nway noprint;
  class GRPC BLK;
  var VAL;
  output out=work.stats(drop=_TYPE_ _FREQ_)
    n=NN mean=MEAN std=SD median=MED min=MIN max=MAX;
run;

data work.statx;
  set work.stats;
  MEAN=round(MEAN,0.1); SD=round(SD,0.01); MED=round(MED,0.1); MIN=round(MIN,1); MAX=round(MAX,1);
  length TXT $60 GID $4;
  GID='G'||strip(put(GRPC,best12.));
  STAT=1;
  if NN>0 then TXT=strip(put(NN,best12.));
  else TXT='';
  output;
  STAT=2;
  if NN>=2 then TXT=strip(put(MEAN,8.1)) || ' (' || strip(put(SD,8.2)) || ')';
  else if NN=1 then TXT=strip(put(MEAN,8.1)) || ' (NE)';
  else TXT='';
  output;
  STAT=3;
  if NN>0 then TXT=strip(put(MED,8.1));
  else TXT='';
  output;
  STAT=4;
  if NN>0 then TXT=strip(put(MIN,8.0)) || ', ' || strip(put(MAX,8.0));
  else TXT='';
  output;
  keep BLK STAT GID TXT;
run;

data work.staty;
  set work.statx;
  RK=BLK*10+STAT;
  keep RK GID TXT;
run;

proc sort data=work.staty;
  by RK GID;
run;

proc transpose data=work.staty out=work.wide(drop=_NAME_);
  by RK;
  id GID;
  var TXT;
run;

/* row frame: 7 blocks x (header + 4 statistics + blank) = 41 rows */
data work.frame;
  length ROW1 ROW2 $120;
  ORD=0;
  do B=1 to 7;
    ORD+1;
    RK=B*10;
    ROW1='';
    if B=1 then ROW2='Baseline';
    else if B=2 then ROW2='Week 8';
    else if B=3 then ROW2='Week 8 Change from Baseline';
    else if B=4 then ROW2='Week 16';
    else if B=5 then ROW2='Week 16 Change from Baseline';
    else if B=6 then ROW2='Week 24';
    else ROW2='Week 24 Change from Baseline';
    output;
    do S=1 to 4;
      ORD+1;
      RK=B*10+S;
      ROW1='';
      if S=1 then ROW2='  n';
      else if S=2 then ROW2='  Mean (SD)';
      else if S=3 then ROW2='  Median';
      else ROW2='  Min, Max';
      output;
    end;
    if B<7 then do;
      ORD+1;
      RK=B*10+9;
      ROW1='';
      ROW2='';
      output;
    end;
  end;
  keep ORD RK ROW1 ROW2;
run;

/* attach constant parameter label and header N values to every row */
data work.frame3;
  set work.frame;
  KEY=1;
run;

data work.pconst2;
  set work.pconst;
  KEY=1;
run;

proc sort data=work.frame3;
  by KEY;
run;

proc sort data=work.pconst2;
  by KEY;
run;

data work.frame2;
  merge work.frame3 work.pconst2;
  by KEY;
run;

proc sort data=work.frame2;
  by RK;
run;

proc sort data=work.wide;
  by RK;
run;

data work.comb;
  merge work.frame2 work.wide;
  by RK;
run;

data work.display;
  length ROW1 ROW2 $120 PLACEBO TRTLOW TRTHIGH OVERALL $60;
  set work.comb;
  if ORD=1 then ROW1=PLABEL;
  PLACEBO=G1;
  TRTLOW=G2;
  TRTHIGH=G3;
  OVERALL=G4;
  array displayv{4} PLACEBO TRTLOW TRTHIGH OVERALL;
  do j=1 to 4;
    if strip(ROW2)='n' and displayv{j}='' then displayv{j}='0';
    else if strip(ROW2) in ('Mean (SD)','Median','Min, Max') and displayv{j}='' then displayv{j}='NE';
  end;
  keep ROW1 ROW2 PLACEBO TRTLOW TRTHIGH OVERALL NPL NLOW NHIGH NALL ORD;
run;

proc sort data=work.display;
  by ORD;
run;

libname &mem xport "/work/output/data/&xpt";
data &mem..final;
  set work.display;
run;


%mend mkrep;

/* primary output: ACTOT, Observed Case */
%mkrep(pc=ACTOT,mt=OC,xpt=final.xpt,mem=final);

/* ACTOT, LOCF */
%mkrep(pc=ACTOT,mt=LOCF,xpt=totlocf.xpt,mem=totlocf);

/* ADAS-Cog item scores: separate output per PARAMCD and method */
%mkrep(pc=ACITM01,mt=OC,xpt=itm01oc.xpt,mem=itm01oc);
%mkrep(pc=ACITM01,mt=LOCF,xpt=itm01loc.xpt,mem=itm01loc);
%mkrep(pc=ACITM02,mt=OC,xpt=itm02oc.xpt,mem=itm02oc);
%mkrep(pc=ACITM02,mt=LOCF,xpt=itm02loc.xpt,mem=itm02loc);
%mkrep(pc=ACITM03,mt=OC,xpt=itm03oc.xpt,mem=itm03oc);
%mkrep(pc=ACITM03,mt=LOCF,xpt=itm03loc.xpt,mem=itm03loc);
%mkrep(pc=ACITM04,mt=OC,xpt=itm04oc.xpt,mem=itm04oc);
%mkrep(pc=ACITM04,mt=LOCF,xpt=itm04loc.xpt,mem=itm04loc);
%mkrep(pc=ACITM05,mt=OC,xpt=itm05oc.xpt,mem=itm05oc);
%mkrep(pc=ACITM05,mt=LOCF,xpt=itm05loc.xpt,mem=itm05loc);
%mkrep(pc=ACITM06,mt=OC,xpt=itm06oc.xpt,mem=itm06oc);
%mkrep(pc=ACITM06,mt=LOCF,xpt=itm06loc.xpt,mem=itm06loc);
%mkrep(pc=ACITM07,mt=OC,xpt=itm07oc.xpt,mem=itm07oc);
%mkrep(pc=ACITM07,mt=LOCF,xpt=itm07loc.xpt,mem=itm07loc);
%mkrep(pc=ACITM08,mt=OC,xpt=itm08oc.xpt,mem=itm08oc);
%mkrep(pc=ACITM08,mt=LOCF,xpt=itm08loc.xpt,mem=itm08loc);
%mkrep(pc=ACITM09,mt=OC,xpt=itm09oc.xpt,mem=itm09oc);
%mkrep(pc=ACITM09,mt=LOCF,xpt=itm09loc.xpt,mem=itm09loc);
%mkrep(pc=ACITM10,mt=OC,xpt=itm10oc.xpt,mem=itm10oc);
%mkrep(pc=ACITM10,mt=LOCF,xpt=itm10loc.xpt,mem=itm10loc);
%mkrep(pc=ACITM11,mt=OC,xpt=itm11oc.xpt,mem=itm11oc);
%mkrep(pc=ACITM11,mt=LOCF,xpt=itm11loc.xpt,mem=itm11loc);
%mkrep(pc=ACITM12,mt=OC,xpt=itm12oc.xpt,mem=itm12oc);
%mkrep(pc=ACITM12,mt=LOCF,xpt=itm12loc.xpt,mem=itm12loc);
%mkrep(pc=ACITM13,mt=OC,xpt=itm13oc.xpt,mem=itm13oc);
%mkrep(pc=ACITM13,mt=LOCF,xpt=itm13loc.xpt,mem=itm13loc);
%mkrep(pc=ACITM14,mt=OC,xpt=itm14oc.xpt,mem=itm14oc);
%mkrep(pc=ACITM14,mt=LOCF,xpt=itm14loc.xpt,mem=itm14loc);
