from django.urls import path
from django.views.generic.base import RedirectView

from . import views

app_name = "explore"

urlpatterns = [
    path("", views.explore_tree_view, name="home"),
    path("tree/", views.explore_tree_view, name="tree"),
    path("switch/", views.explore_switch_view, name="switch"),   # the header's prod / dev switch: ?from=<page> → the same page on this instance where it exists
    path("browse/", views.explore_view, name="browse"),
    path("hierarchy/", views.explore_hierarchy_view, name="hierarchy"),
    path("hierarchy/summary/", views.explore_type_summary_view, name="type_summary"),
    path("status/", views.explore_production_overview_view, name="production_overview"),   # #199: every consortium, as last read
    path("schedule/", views.explore_production_schedule_view, name="production_schedule"),   # #206: the P6 schedule as last uploaded (the Detector area's third page)
    path("schedule/upload/", views.explore_production_p6_view, name="production_p6"),   # #206: upload the P6 schedule
    path("people/", views.explore_people_view, name="people"),   # #274: HWDB's users and roles as the Explorer has them, and their refresh
    path("issues/", views.explore_issues_view, name="issues"),   # #269 / #270: the technical issues as GitHub lists them, Open and Closed with filters — the Explorer's own tables, one list on every instance
    path("issues/export.<str:fmt>", views.explore_issues_export_view, name="issues_export"),   # #272: the list as filtered, a .csv or .xlsx file
    path("issues/new/", views.explore_issue_edit_view, name="issue_new"),
    path("issues/preview/", views.explore_issue_preview_view, name="issue_preview"),   # #270: the Preview tab of a description's or a comment's box
    path("issues/<int:number>/", views.explore_issue_view, name="issue"),
    path("issues/<int:number>/edit/", views.explore_issue_edit_view, name="issue_edit"),
    path("issues/<int:number>/subscribe/", views.explore_issue_subscribe_view, name="issue_subscribe"),   # #275: follow an issue, or stop
    path("issues/<int:number>/comment/", views.explore_issue_comment_view, name="issue_comment"),   # #270: a comment, a status as of a date, or both
    path("issues/<int:number>/comment/<int:event_id>/", views.explore_issue_comment_edit_view, name="issue_comment_edit"),
    path("issues/<int:number>/date/<int:event_id>/", views.explore_issue_date_view, name="issue_date"),   # #273: a status line's date, changed afterwards
    path("installation/", views.explore_installation_overview_view, name="installation_overview"),   # #217: every installation plan, as last read
    path("installation/<str:part_type_id>/", views.explore_installation_plan_view, name="installation_plan"),   # #217: one plan's steps table, live
    path("installation/<str:part_type_id>/edit/", views.explore_installation_edit_view, name="installation_edit"),
    path("installation/<str:part_type_id>/map/", views.explore_installation_map_view, name="installation_map"),   # #219: the 3D map
    path("installation/<str:part_type_id>/positions/", views.explore_installation_positions_view, name="installation_positions"),   # #241: the detector's catalogue of Detector Positions
    path("installation/<str:part_type_id>/positions/edit/", views.explore_installation_positions_edit_view, name="installation_positions_edit"),   # #244: the catalogue's editor
    path("installation/<str:part_type_id>/units/", views.explore_installation_units_view, name="installation_units"),
    path("installation/<str:part_type_id>/units/<str:group>/", views.explore_installation_units_view, name="installation_units_of"),   # #218: one component's items, a page at a time   # #218: the plan's components as groups of their items
    path("status/<str:part_type_id>/", views.explore_production_status_view, name="production_status"),   # #199: one consortium, live
    path("status/<str:part_type_id>/export.<str:fmt>", views.explore_production_export_view, name="production_export"),   # the table as a .csv or .xlsx file (Chao 2026-12-03)
    path("status/<str:part_type_id>/roles/", views.explore_production_roles_view, name="production_roles"),   # a role onto every type of the table — administrators (Chao 2026-12-04)
    path("status/<str:part_type_id>/resources/", views.explore_production_resources_view, name="production_resources"),   # #213: the list as a table of resources, generated
    path("status/<str:part_type_id>/resources/edit/", views.explore_production_resources_edit_view, name="production_resources_edit"),   # #231: its own columns of links, and the checklists left out
    path("exec-summary/<str:part_type_id>/", views.explore_type_es_view, name="type_es"),   # #213: the type's items, each with its ES
    path("plan/<str:part_type_id>/batch-keys/", views.explore_production_batch_keys_view, name="production_batch_keys"),   # #261: the plan page's Batch key picker — the number keys in the type's items
    path("plan/<str:part_type_id>/", views.explore_production_plan_view, name="production_plan"),   # #200: a type's production plan + history
    path("plan-list/groups/", views.explore_production_groups_view, name="production_groups"),   # #232: the mirror's systems and subsystems, for the list editor
    path("plan-list/<str:part_type_id>/", views.explore_production_list_view, name="production_list"),   # #200: a consortium type's component list
    path("type-positions/<str:part_type_id>/", views.explore_type_positions_view,
         name="type_positions"),
    path("type-locations/<str:part_type_id>/", views.explore_type_locations_view,
         name="type_locations"),
    path("shipments/", views.shipments_view, name="shipments"),
    path("shipments/search/", views.explore_shipments_search_api_view,
         name="shipments_search_api"),
    path("shipments/order/", views.explore_shipment_order_view, name="shipment_order"),
    path("activities/", views.explore_activities_view, name="activities"),
    path("watch/", views.explore_watch_toggle_view, name="watch_toggle"),
    path("watch/seen/", views.explore_watch_seen_view, name="watch_seen"),
    path("search/", views.explore_search_view, name="search"),
    path("search/api/", views.explore_search_api_view, name="search_api"),
    path("docs/", views.explore_docs_view, name="docs"),
    path("docs/plots/", views.explore_docs_plots_view, name="docs_plots"),
    path("docs/checklist-editor/", views.explore_docs_checklist_editor_view, name="docs_checklist_editor"),
    path("docs/permissions/", views.explore_docs_permissions_view, name="docs_permissions"),   # who may write what in HWDB (Chao 2026-10-09)
    path("walkthroughs/", views.explore_walkthroughs_view, name="walkthroughs"),   # #276: playable training, a topic at a time
    path("walkthroughs/<slug:slug>/", views.explore_walkthrough_view, name="walkthrough"),
    path("walkthroughs/<slug:slug>/<slug:size>/<int:step>.jpg", views.explore_walkthrough_picture_view, name="walkthrough_picture"),
    path("institutions/", views.explore_institutions_view, name="institutions"),
    path("lookup/<str:part_id>/", views.explore_lookup_view, name="lookup"),
    path("checklist-map/<str:part_id>/", views.explore_checklist_map_view, name="checklist_map"),
    path("serial/<str:part_type_id>/", views.explore_serial_view, name="serial"),
    path("count/", views.explore_type_count_view, name="type_count"),   # #186: ?types=T1|T2&status=a|b
    path("pid-list/<str:part_type_id>/", views.explore_pid_list_view, name="pid_list"),
    path("scan/", views.explore_scan_view, name="scan"),
    path("scan/submit/", views.explore_scan_submit_view, name="scan_submit"),
    path("scan/feed/", views.explore_scan_feed_view, name="scan_feed"),
    path("scan/ack/", views.explore_scan_ack_view, name="scan_ack"),
    path("scan/outcome/", views.explore_scan_outcome_view, name="scan_outcome"),
    path("box-create/<str:part_type_id>/", views.explore_box_create_view,
         name="box_create"),
    path("test-date/<str:part_type_id>/", views.explore_test_date_view, name="test_date"),
    path("shipping-type/<str:part_type_id>/", views.explore_shipping_type_toggle_view,
         name="shipping_type_toggle"),
    path("type-class/<str:part_type_id>/", views.explore_type_class_view,
         name="type_class"),   # the Category dropdown: none / shipping container / consortium type (#101, #199)
    path("box-type/<str:part_type_id>/", views.explore_box_type_view,
         name="box_type"),
    path("es-config/<str:part_type_id>/", views.explore_es_config_view,
         name="es_config"),
    path("es-config/<str:part_type_id>/preview/", views.explore_es_preview_view,
         name="es_preview"),
    path("checklist-config/<str:part_type_id>/",
         views.explore_checklist_config_view, name="checklist_config"),
    path("text-preview/", views.explore_text_preview_view, name="text_preview"),   # the cell text editor's live preview (Chao 2026-10-08)
    path("checklist-config/<str:part_type_id>/preview/",
         views.explore_checklist_preview_view, name="checklist_preview"),
    path("checklist-config/<str:part_type_id>/asset/",
         views.explore_checklist_asset_view, name="checklist_asset"),
    path("items-edit/<str:part_type_id>/", views.explore_items_edit_view, name="items_edit"),
    path("labels/<str:part_type_id>/", views.explore_labels_view, name="labels"),
    path("upload/<str:part_type_id>/", views.explore_sheet_upload_view, name="sheet_upload"),
    path("upload/<str:part_type_id>/<int:job_id>/", views.explore_sheet_upload_view, name="sheet_upload"),
    path("part-new/<str:part_type_id>/", views.explore_item_create_view,
         name="item_create"),
    path("checklist/<str:part_type_id>/<str:name>/",
         views.explore_type_checklist_view, name="type_checklist"),
    path("checklist/<str:part_type_id>/<str:name>/blank/",
         views.explore_checklist_blank_view, name="checklist_blank"),
    path("checklist-names/<str:part_type_id>/",
         views.explore_checklist_names_view, name="checklist_names"),
    path("checklist-bookmark/", views.explore_checklist_bookmark_view,
         name="checklist_bookmark"),
    path("sw.js", views.explore_sw_view, name="sw"),
    path("profile/", views.explore_profile_view, name="profile"),
    path("watching/", views.explore_watching_view, name="watching"),   # what the login watches and its recent events — the profile page's watch sections, a page of their own (Chao 2026-12-21)
    path("ops/", views.explore_ops_view, name="ops"),   # #194: OPS_USERS only, 404 otherwise
    path("ops/errors/", views.explore_ops_errors_view, name="ops_errors"),
    path("ops/sync-errors/", views.explore_ops_sync_errors_view, name="ops_sync_errors"),
    path("login/", views.login_view, name="login"),
    path("login/poll/", views.login_poll_view, name="login_poll"),
    path("sync/", views.explore_sync_view, name="sync"),
    path("plots/", views.explore_plots_view, name="plots"),
    path("plot/<str:part_type_id>/", views.explore_plot_view, name="plot"),
    path("plot/<str:part_type_id>/data/", views.explore_plot_data_view, name="plot_data"),
    path("plot/<str:part_type_id>/sources/", views.explore_plot_sources_view, name="plot_sources"),
    path("plot/<str:part_type_id>/test-data/", views.explore_plot_test_data_sync_view,
         name="plot_test_data_sync"),
    path("plot/<str:part_type_id>/tests/<int:test_type_id>/keys/",
         views.explore_plot_test_keys_view, name="plot_test_keys"),
    path("plot/<str:part_type_id>/tests/<int:test_type_id>/items/",
         views.explore_plot_test_items_view, name="plot_test_items"),
    path("plot/<str:part_type_id>/tests/<int:test_type_id>/values/",
         views.explore_plot_test_values_view, name="plot_test_values"),
    path("sync-tests/<str:part_type_id>/", views.explore_node_sync_view, name="node_sync"),
    path("sync-system/<int:system_id>/", views.explore_system_sync_view, name="system_sync"),
    path("sync-shipments/<str:part_type_id>/", views.explore_shipment_sync_view, name="shipment_sync"),
    path("shipment-image/<str:image_id>/", views.explore_shipment_image_view, name="shipment_image"),
    path("test-data/<str:part_id>/<str:test_type_id>/", views.explore_test_data_view, name="test_data"),
    path("part/<str:part_id>/", views.explore_part_view, name="part"),
    path("part/<str:part_id>/location/", views.explore_part_location_view,
         name="part_location"),
    path("part/<str:part_id>/pack/", views.explore_box_pack_view, name="box_pack"),
    path("part/<str:part_id>/edit/", views.explore_part_edit_view, name="part_edit"),
    path("part/<str:part_id>/test/", views.explore_part_test_view, name="part_test"),
    path("part/<str:part_id>/attach/", views.explore_part_attach_view, name="part_attach"),
    path("part/<str:part_id>/spec-delete/", views.explore_spec_delete_view,
         name="spec_delete"),
    path("part/<str:part_id>/refresh-shipment/", views.explore_shipment_refresh_view,
         name="shipment_refresh"),
    path("part/<str:part_id>/exec-summary/", views.explore_exec_summary_view,
         name="exec_summary"),
    path("part/<str:part_id>/exec-summary/plot/<int:index>/",
         views.explore_es_plot_view, name="es_plot"),
    path("part/<str:part_id>/es-subtree/", views.explore_es_subtree_view,
         name="es_subtree"),
    path("part/<str:part_id>/checklist/<str:name>/", views.explore_checklist_view,
         name="checklist"),
    path("part/<str:part_id>/preship/", views.explore_preship_view, name="preship"),
    path("part/<str:part_id>/shipping/", views.explore_shipping_view, name="shipping"),
    path("part/<str:part_id>/receiving/", views.explore_receiving_view, name="receiving"),
    path("part/<str:part_id>/box-reset/", views.explore_box_reset_view, name="box_reset"),
    path("assembly/<str:part_id>/", views.explore_assembly_view, name="assembly"),
    path("ancestors/<str:part_id>/", views.explore_ancestors_view, name="ancestors"),   # Anselmo 2026-12-01: the containers above an item, for the part page's Inside row
    path("cables/dashboard/", views.explore_cable_dashboard_view, name="cable_dashboard"),   # #230: the cables of one cable type, from the mirror
    path("cables/", views.explore_cables_view, name="cables"),   # #226: the way into the Cable connections page, ?pid= typed or scanned
    path("part/<str:part_id>/cables/", views.explore_cables_view, name="cable_connections"),   # #226: one endpoint device's cable connections
    path("cables/picture/<str:part_type_id>/", views.explore_cable_map_view, name="cable_map"),   # #228: a type's picture and markers
    path("type/<str:part_type_id>/subcomponents/", views.explore_type_tree_view, name="type_tree"),   # Anselmo 2026-12-01: what a type is made of, its subcomponents to the bottom
    path("type/<str:part_type_id>/specs/", views.explore_type_specs_view, name="type_specs"),   # #260: the versions of a type's Item Specs template, each against the one before
    path("part/<str:part_id>/parts/", views.explore_part_tree_view, name="part_tree"),   # #213 round 2: the item's linked parts, one level at a time
    path("items/<str:part_type_id>/", views.explore_type_items_view, name="type_items"),   # #213 round 2: the type's items with each one's checklists, ES and linked parts
    # The box page is now the generic part page (ADR-0014); keep old links working.
    path("shipment/<str:part_id>/",
         RedirectView.as_view(pattern_name="explore:part", permanent=True),
         name="shipment_detail"),
    # Drill-in node deep links (kept last so the specific routes above win).
    path("<path:trail>/", views.explore_view, name="node"),
]
