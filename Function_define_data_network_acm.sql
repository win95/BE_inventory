-- DROP SCHEMA reporting;

CREATE SCHEMA reporting AUTHORIZATION "root-pmo";

COMMENT ON SCHEMA reporting IS 'Store/function/view phuc vu bao cao, chi doc tu marts.';

-- DROP FUNCTION reporting.fn_network_kpi(date, date, text, text, bool);

CREATE OR REPLACE FUNCTION reporting.fn_network_kpi(p_from date, p_to date, p_province_code text DEFAULT NULL::text, p_business_category text DEFAULT NULL::text, p_is_network boolean DEFAULT NULL::boolean)
 RETURNS TABLE(views bigint, views_prev bigint, views_change_pct numeric, avg_views_per_day numeric, views_per_minute numeric, places bigint, places_prev bigint, partners bigint, partners_prev bigint, provinces bigint, provinces_total bigint)
 LANGUAGE sql
 STABLE
AS $function$
with prm as (
    select p_from                        as d1,
           p_to                          as d2,
           (p_to - p_from + 1)           as n_days,
           p_from - (p_to - p_from + 1)  as d1_prev,
           p_from - 1                    as d2_prev
),
fp as (   -- place theo bộ lọc
    select p.place_id, p.owner_workspace_id, p.province_v2_code, p.created_date::date as created_day
    from marts.dim_place p
    where (p_province_code is null     or p.province_v2_code  = p_province_code)
      and (p_business_category is null or p.business_category = p_business_category)
),
v as (
    select coalesce(sum(f.views) filter (where f.timeline_day between prm.d1 and prm.d2), 0)           as cur,
           coalesce(sum(f.views) filter (where f.timeline_day between prm.d1_prev and prm.d2_prev), 0) as prev
    from marts.fact_campaign_daily f
    cross join prm
    where f.timeline_day between prm.d1_prev and prm.d2
      and (p_is_network is null or f.is_network = p_is_network)
      and ((p_province_code is null and p_business_category is null)
           or f.place_id in (select place_id from fp))
),
pl as (
    select count(*)                                    filter (where fp.created_day <= prm.d2)      as cur,
           count(*)                                    filter (where fp.created_day <= prm.d2_prev) as prev,
           count(distinct w.workspace_id)              filter (where fp.created_day <= prm.d2)      as ws_cur,
           count(distinct w.workspace_id)              filter (where fp.created_day <= prm.d2_prev) as ws_prev,
           count(distinct fp.province_v2_code)         filter (where fp.created_day <= prm.d2)      as prov
    from fp
    cross join prm
    left join marts.dim_workspace w on w.workspace_id = fp.owner_workspace_id
)
select v.cur::bigint,
       v.prev::bigint,
       round(100.0 * (v.cur - v.prev) / nullif(v.prev, 0), 1),
       round(v.cur::numeric / prm.n_days, 1),
       round(v.cur::numeric / prm.n_days / 1440, 1),
       pl.cur,
       pl.prev,
       pl.ws_cur,
       pl.ws_prev,
       pl.prov,
       (select count(*) from marts.dim_province)
from v, pl, prm
$function$
;

COMMENT ON FUNCTION reporting.fn_network_kpi(date, date, text, text, bool) IS 'Thẻ KPI trang Mạng lưới tiếp cận. Trả 1 dòng: views/views_prev (lượt tiếp cận kỳ này/kỳ trước cùng độ dài), views_change_pct (%), avg_views_per_day, views_per_minute (= trung bình ngày / 1440), places/places_prev (số địa điểm đã tạo tới cuối kỳ, kể cả không chạy quảng cáo), partners/partners_prev (số workspace sở hữu các địa điểm đó), provinces (số tỉnh v2 có địa điểm), provinces_total (34). Tham số: p_from, p_to, p_province_code (mã tỉnh v2, NULL = toàn quốc), p_business_category (NULL = tất cả), p_is_network (NULL = không lọc).';

-- Permissions

ALTER FUNCTION reporting.fn_network_kpi(date, date, text, text, bool) OWNER TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_network_kpi(date, date, text, text, bool) TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_network_kpi(date, date, text, text, bool) TO PUBLIC;

-- DROP FUNCTION reporting.fn_places_by_category_mien(date);

CREATE OR REPLACE FUNCTION reporting.fn_places_by_category_mien(p_to date DEFAULT CURRENT_DATE)
 RETURNS TABLE(business_category text, mien text, places bigint)
 LANGUAGE sql
 STABLE
AS $function$
select p.business_category,
       p.mien::text,
       count(*)
from marts.dim_place p
where p.created_date::date <= p_to
group by p.business_category, p.mien
order by p.business_category, p.mien
$function$
;

COMMENT ON FUNCTION reporting.fn_places_by_category_mien(date) IS 'Số địa điểm (kể cả không chạy quảng cáo, đã tạo tới p_to) theo loại địa điểm × miền. business_category NULL = chưa có nhãn; mien NULL = chưa xác định được tỉnh.';

-- Permissions

ALTER FUNCTION reporting.fn_places_by_category_mien(date) OWNER TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_places_by_category_mien(date) TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_places_by_category_mien(date) TO PUBLIC;

-- DROP FUNCTION reporting.fn_reach_by_category(date, date, text, bool);

CREATE OR REPLACE FUNCTION reporting.fn_reach_by_category(p_from date, p_to date, p_province_code text DEFAULT NULL::text, p_is_network boolean DEFAULT NULL::boolean)
 RETURNS TABLE(business_category text, places bigint, partners bigint, views bigint, avg_views_per_day numeric, views_share_pct numeric)
 LANGUAGE sql
 STABLE
AS $function$
with fp as (
    select p.place_id, p.owner_workspace_id, p.business_category
    from marts.dim_place p
    where p.created_date::date <= p_to
      and (p_province_code is null or p.province_v2_code = p_province_code)
),
fv as (
    select f.place_id, sum(f.views) as views
    from marts.fact_campaign_daily f
    where f.timeline_day between p_from and p_to
      and (p_is_network is null or f.is_network = p_is_network)
    group by f.place_id
),
agg as (
    select fp.business_category,
           count(*)                                       as places,
           count(distinct fp.owner_workspace_id)
               filter (where exists (select 1 from marts.dim_workspace w
                                     where w.workspace_id = fp.owner_workspace_id)) as partners,
           coalesce(sum(fv.views), 0)                     as views
    from fp
    left join fv on fv.place_id = fp.place_id
    group by fp.business_category
)
select a.business_category,
       a.places,
       a.partners,
       a.views::bigint,
       round(a.views::numeric / (p_to - p_from + 1), 1),
       round(100.0 * a.views / nullif(sum(a.views) over (), 0), 1)
from agg a
order by a.views desc, a.places desc
$function$
;

COMMENT ON FUNCTION reporting.fn_reach_by_category(date, date, text, bool) IS 'Theo loại địa điểm (business_category; NULL = place chưa có nhãn). Cột: business_category, places (địa điểm đã tạo tới p_to, kể cả không chạy quảng cáo), partners (số workspace sở hữu), views, avg_views_per_day, views_share_pct (% tổng lượt).';

-- Permissions

ALTER FUNCTION reporting.fn_reach_by_category(date, date, text, bool) OWNER TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_reach_by_category(date, date, text, bool) TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_reach_by_category(date, date, text, bool) TO PUBLIC;

-- DROP FUNCTION reporting.fn_reach_by_province(date, date, text, bool);

CREATE OR REPLACE FUNCTION reporting.fn_reach_by_province(p_from date, p_to date, p_business_category text DEFAULT NULL::text, p_is_network boolean DEFAULT NULL::boolean)
 RETURNS TABLE(rank bigint, province_code text, province_name text, region_name text, mien text, views bigint, avg_views_per_day numeric, places bigint, partners bigint, top_categories text)
 LANGUAGE sql
 STABLE
AS $function$
with fp as (
    select p.place_id, p.owner_workspace_id, p.province_v2_code, p.business_category
    from marts.dim_place p
    where p.created_date::date <= p_to
      and (p_business_category is null or p.business_category = p_business_category)
),
fv as (   -- lượt tiếp cận theo place
    select f.place_id, sum(f.views) as views
    from marts.fact_campaign_daily f
    where f.timeline_day between p_from and p_to
      and (p_is_network is null or f.is_network = p_is_network)
    group by f.place_id
),
by_province as (
    select fp.province_v2_code,
           coalesce(sum(fv.views), 0)                                         as views,
           count(*)                                                           as places,
           count(distinct fp.owner_workspace_id)
               filter (where exists (select 1 from marts.dim_workspace w
                                     where w.workspace_id = fp.owner_workspace_id)) as partners
    from fp
    left join fv on fv.place_id = fp.place_id
    group by fp.province_v2_code
),
by_category as (   -- 2 loại địa điểm nhiều lượt nhất mỗi tỉnh
    select province_v2_code, string_agg(business_category, ' · ' order by rn) as top_categories
    from (
        select fp.province_v2_code, fp.business_category,
               row_number() over (partition by fp.province_v2_code order by sum(fv.views) desc) as rn
        from fp
        join fv on fv.place_id = fp.place_id
        where fp.business_category is not null
        group by fp.province_v2_code, fp.business_category
    ) x
    where rn <= 2
    group by province_v2_code
)
select rank() over (order by coalesce(b.views, 0) desc),
       d.province_code::text,
       d.province_name::text,
       d.region_name::text,
       d.mien::text,
       coalesce(b.views, 0)::bigint,
       round(coalesce(b.views, 0)::numeric / (p_to - p_from + 1), 1),
       coalesce(b.places, 0),
       coalesce(b.partners, 0),
       c.top_categories
from marts.dim_province d
left join by_province b on b.province_v2_code = d.province_code
left join by_category c on c.province_v2_code = d.province_code
order by 1, d.province_name
$function$
;

COMMENT ON FUNCTION reporting.fn_reach_by_province(date, date, text, bool) IS 'Lượt tiếp cận theo 34 tỉnh v2 (đủ 34 dòng, tỉnh không có số liệu = 0). Cột: rank (hạng toàn quốc theo views), province_code, province_name, region_name, mien, views, avg_views_per_day, places (địa điểm đã tạo tới p_to, kể cả không chạy quảng cáo), partners (số workspace sở hữu), top_categories (2 loại địa điểm nhiều lượt nhất, nối bằng " · "). Top 10: lấy rank <= 10.';

-- Permissions

ALTER FUNCTION reporting.fn_reach_by_province(date, date, text, bool) OWNER TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_reach_by_province(date, date, text, bool) TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_reach_by_province(date, date, text, bool) TO PUBLIC;

-- DROP FUNCTION reporting.fn_reach_by_mien(date, date, text, bool);

CREATE OR REPLACE FUNCTION reporting.fn_reach_by_mien(p_from date, p_to date, p_business_category text DEFAULT NULL::text, p_is_network boolean DEFAULT NULL::boolean)
 RETURNS TABLE(mien text, views bigint, avg_views_per_day numeric, places bigint, provinces bigint)
 LANGUAGE sql
 STABLE
AS $function$
select r.mien,
       sum(r.views)::bigint,
       round(sum(r.views)::numeric / (p_to - p_from + 1), 1),
       sum(r.places)::bigint,
       count(*) filter (where r.places > 0)
from reporting.fn_reach_by_province(p_from, p_to, p_business_category, p_is_network) r
group by r.mien
order by case r.mien when 'Miền Bắc' then 1 when 'Miền Trung' then 2 when 'Miền Nam' then 3 else 4 end
$function$
;

COMMENT ON FUNCTION reporting.fn_reach_by_mien(date, date, text, bool) IS 'Tổng theo 3 miền (từ fn_reach_by_province). Cột: mien, views, avg_views_per_day, places, provinces (số tỉnh có địa điểm).';

-- Permissions

ALTER FUNCTION reporting.fn_reach_by_mien(date, date, text, bool) OWNER TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_reach_by_mien(date, date, text, bool) TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_reach_by_mien(date, date, text, bool) TO PUBLIC;

-- DROP FUNCTION reporting.fn_reach_timeseries(text, date, date, text, text, bool);

CREATE OR REPLACE FUNCTION reporting.fn_reach_timeseries(p_grain text, p_from date, p_to date, p_province_code text DEFAULT NULL::text, p_business_category text DEFAULT NULL::text, p_is_network boolean DEFAULT NULL::boolean)
 RETURNS TABLE(period_start date, period_end date, days integer, views bigint, avg_views_per_day numeric)
 LANGUAGE sql
 STABLE
AS $function$
with periods as (
    select s::date                                                             as period_start,
           least((s + ('1 ' || p_grain)::interval - interval '1 day')::date, p_to) as period_end
    from generate_series(date_trunc(p_grain, p_from::timestamp),
                         date_trunc(p_grain, p_to::timestamp),
                         ('1 ' || p_grain)::interval) s
),
fp as (
    select p.place_id
    from marts.dim_place p
    where (p_province_code is null     or p.province_v2_code  = p_province_code)
      and (p_business_category is null or p.business_category = p_business_category)
),
daily as (
    select f.timeline_day, sum(f.views) as views
    from marts.fact_campaign_daily f
    where f.timeline_day between p_from and p_to
      and (p_is_network is null or f.is_network = p_is_network)
      and ((p_province_code is null and p_business_category is null)
           or f.place_id in (select place_id from fp))
    group by f.timeline_day
)
select pr.period_start,
       pr.period_end,
       (pr.period_end - greatest(pr.period_start, p_from) + 1),
       coalesce(sum(d.views), 0)::bigint,
       round(coalesce(sum(d.views), 0)::numeric / (pr.period_end - greatest(pr.period_start, p_from) + 1), 1)
from periods pr
left join daily d on d.timeline_day between greatest(pr.period_start, p_from) and pr.period_end
group by pr.period_start, pr.period_end
order by pr.period_start
$function$
;

COMMENT ON FUNCTION reporting.fn_reach_timeseries(text, date, date, text, text, bool) IS 'Lượt tiếp cận theo ngày/tuần/tháng (p_grain = day | week | month; tuần bắt đầu thứ Hai). Trả đủ mọi kỳ trong [p_from, p_to], kỳ không có số liệu = 0. Kỳ đầu/cuối có thể không đủ ngày → xem cột days. Cột: period_start, period_end, days, views, avg_views_per_day.';

-- Permissions

ALTER FUNCTION reporting.fn_reach_timeseries(text, date, date, text, text, bool) OWNER TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_reach_timeseries(text, date, date, text, text, bool) TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_reach_timeseries(text, date, date, text, text, bool) TO PUBLIC;

-- DROP FUNCTION reporting.fn_top_partners(date, date, int4, text, text, bool);

CREATE OR REPLACE FUNCTION reporting.fn_top_partners(p_from date, p_to date, p_limit integer DEFAULT 10, p_province_code text DEFAULT NULL::text, p_business_category text DEFAULT NULL::text, p_is_network boolean DEFAULT NULL::boolean)
 RETURNS TABLE(rank bigint, workspace_id bigint, workspace_name text, workspace_class text, business_category text, views bigint, places bigint)
 LANGUAGE sql
 STABLE
AS $function$
with fp as (
    select p.place_id
    from marts.dim_place p
    where (p_province_code is null     or p.province_v2_code  = p_province_code)
      and (p_business_category is null or p.business_category = p_business_category)
),
wv as (
    select f.workspace_id, sum(f.views) as views, count(distinct f.place_id) as places
    from marts.fact_campaign_daily f
    where f.timeline_day between p_from and p_to
      and (p_is_network is null or f.is_network = p_is_network)
      and ((p_province_code is null and p_business_category is null)
           or f.place_id in (select place_id from fp))
    group by f.workspace_id
),
ranked as (
    select wv.*, rank() over (order by wv.views desc) as rnk
    from wv
)
select r.rnk,
       r.workspace_id,
       w.workspace_name::text,
       w.workspace_class_name::text,
       w.business_category,
       r.views::bigint,
       r.places
from ranked r
left join marts.dim_workspace w on w.workspace_id = r.workspace_id
where r.rnk <= p_limit
order by r.rnk, r.workspace_id
$function$
;

COMMENT ON FUNCTION reporting.fn_top_partners(date, date, int4, text, text, bool) IS 'Đối tác hạ tầng lớn = top p_limit (mặc định 10) workspace theo lượt tiếp cận trong kỳ (theo workspace_id của dòng số liệu). Cột: rank, workspace_id, workspace_name, workspace_class (hạng click/tháng), business_category (nhãn của workspace), views, places (số địa điểm có số liệu trong kỳ). Đồng hạng có thể trả nhiều hơn p_limit dòng.';

-- Permissions

ALTER FUNCTION reporting.fn_top_partners(date, date, int4, text, text, bool) OWNER TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_top_partners(date, date, int4, text, text, bool) TO "root-pmo";
GRANT ALL ON FUNCTION reporting.fn_top_partners(date, date, int4, text, text, bool) TO PUBLIC;


-- Permissions

GRANT ALL ON SCHEMA reporting TO "root-pmo";