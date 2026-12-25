-- Real, public events only. Synthetic notes exist solely inside the case_* test schemas.
DROP TABLE IF EXISTS mart.events;
CREATE TABLE mart.events (event_id text PRIMARY KEY, event_date date NOT NULL, title text NOT NULL, body text NOT NULL, source text NOT NULL);
INSERT INTO mart.events VALUES
('PUB-01','2017-09-20','Postal workers'' strike','Correios postal workers across Brazil went on strike from the night of 19 September. The strike ended on 6 October 2017. Parcel deliveries were affected nationwide.','https://exame.com/brasil/greve-paralisa-os-correios-em-20-estados-e-no-distrito-federal'),
('PUB-02','2017-11-24','Black Friday','Black Friday promotions ran across Brazilian online retail, with very high order numbers from 23 to 27 November 2017.','https://mercadoeconsumo.com.br/29/11/2017/noticias/segundo-ebit-e-commerce-faturou-r-32-bilhoes-da-vespera-da-black-friday-a-cyber-monday/'),
('PUB-03','2018-03-12','Short postal workers'' strike','Correios postal workers began a national strike on 12 March 2018. Turnout was low and most unions voted to end it on 13 March.','https://agorarn.com.br/?p=321511'),
('PUB-04','2018-05-21','National truck drivers'' strike','Truck drivers blocked highways in nearly every state for about 11 days from 21 May 2018, cutting fuel supply and stopping road freight across the country.','https://www.fas.usda.gov/data/brazil-economic-impact-brazilian-trucker-strike');
CREATE INDEX ON mart.events USING gin (to_tsvector('english', title || ' ' || body));
