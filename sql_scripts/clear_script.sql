
delete from 
  public.sc_rasp18_rooms;
delete from 
  public.sc_rasp18;
delete from 
  public.sc_rasp18_preps;
delete from 
  public.sc_rasp18_groups;
delete from 
  public.sc_rasp18_days;

delete FROM
  public.sc_department;
delete FROM
  public.sc_disc;
delete FROM
    public.sc_group;
delete FROM
    public.sc_prep;

delete FROM
    public.sc_rasp7;
delete FROM
    public.sc_rasp7_preps;    
delete FROM
    public.sc_rasp7_rooms;
delete FROM
  public.sc_rasp7_groups;


delete FROM
   parser_meta.status;

delete FROM
   parser_meta.requests;

select setval('public.sc_rasp18_rooms_id_seq', 0, false);
select setval('public.sc_rasp18_id_seq', 0, false);
select setval('public.sc_rasp18_preps_id_seq', 0, false);
select setval('public.sc_rasp18_groups_id_seq', 0, false);
select setval('public.sc_rasp18_days_id_seq', 0, false);
select setval('public.sc_department_id_seq', 0, false);
select setval('public.sc_rasp7_id_seq', 0, false);
select setval('public.sc_rasp7_preps_id_seq', 0, false);
select setval('public.sc_rasp7_rooms_id_seq', 0, false);
select setval('public.sc_rasp7_groups_id_seq', 0, false);
