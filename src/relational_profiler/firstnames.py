"""Usual first names of many countries, to recognise a column with the names of people by its values (pii.py), whatever the column is called.

Small letters, without accents. Names that are also common words, places, companies or months are left out. A name that is missing here does no
harm: only some of the values need one that is known.
"""

FIRST_NAMES = """
james john robert michael william david richard joseph thomas charles christopher daniel matthew anthony donald steven stephen paul andrew joshua
kenneth kevin brian george edward ronald timothy jason jeffrey ryan jacob gary nicholas eric jonathan larry justin scott brandon benjamin samuel
gregory alexander patrick dennis jerry tyler aaron henry douglas peter adam nathan zachary walter kyle harold carl arthur gerald roger keith
jeremy lawrence sean albert joe ethan jesse willie billy bryan bruce ralph roy eugene louis philip phillip bobby johnny randy howard vincent russell
bradley oliver oscar leo theo harry charlie alfie archie freddie liam noah logan lucas elijah owen caleb luke isaac evan connor cameron
dylan gavin colin graham stuart neil simon martin craig derek trevor nigel geoffrey malcolm clive barry glenn gordon hugh rupert steve mike tom
tim jim bob ben sam dan dave tony greg ken ron alan allen edwin fred leonard norman raymond stanley marvin calvin herbert clarence ernest frederick
mary patricia jennifer linda elizabeth barbara susan jessica sarah karen lisa nancy betty margaret sandra ashley kimberly emily donna michelle
carol amanda dorothy melissa deborah stephanie rebecca sharon laura cynthia kathleen amy angela shirley anna brenda pamela emma nicole helen
samantha katherine christine debra rachel carolyn janet catherine maria diane ruth julie olivia joyce kelly lauren christina joan evelyn judith
megan andrea cheryl hannah jacqueline martha teresa ann anne sara frances kathryn janice jean abigail alice julia judy sophia denise marilyn
danielle beverly isabella theresa diana natalie brittany charlotte marie kayla alexis lori claire chloe lucy molly ellie zoe ella amelia harriet
eleanor fiona gemma joanne lorraine maureen sheila tracey tracy wendy yvonne heidi jane jill kate katie doris edith ethel mildred esther irene
louise phyllis rosemary sally sue susanna tina vera veronica vivian

hans klaus wolfgang juergen jurgen joerg jorg dieter manfred uwe guenter gunter horst helmut gerhard werner heinz karl karlheinz stefan stephan
andreas matthias markus tobias florian sebastian lukas jonas felix maximilian leon moritz philipp jan niklas fabian dominik christoph bernd
rainer rolf ralf volker holger joachim johann johannes franz friedrich fritz heinrich hermann ludwig otto rudolf siegfried ulrich wilhelm erich
ernst emil egon anton alfred ursula monika petra sabine renate helga karin brigitte ingrid erika gisela gabriele susanne birgit claudia heike
angelika christa hannelore silke anja katrin kathrin tanja nadine melanie stefanie katharina lena leonie greta frieda johanna marlene ilse inge
jutta kerstin martina ute pieter kees joost bram daan lars sven bjorn erik nils olof gunnar goran lennart anders mikael henrik jens soren mads
rasmus frederik kasper magnus knut leif harald haakon hakon trond espen sigurd astrid ingeborg solveig marit hanne mette kirsten lotte pernille
freja signe sofie annika birgitta elin frida gunilla linnea malin ulla eero juha jukka matti mikko pekka timo antti anneli liisa paivi tuula
sanna johan niels willem hendrik marieke annelies

pierre michel andre philippe rene alain jacques bernard marcel claude georges serge laurent pascal thierry stephane frederic nicolas julien
sebastien olivier francois guillaume maxime antoine clement mathieu romain gilles yves henri luc etienne benoit fabrice didier jeanne francoise
monique nathalie isabelle sylvie martine helene christiane valerie sandrine veronique celine aurelie emilie camille manon lea ines
amelie elodie genevieve odile colette simone suzanne yvette damien cedric arnaud

jose antonio manuel francisco juan luis javier carlos miguel rafael pedro pablo alejandro fernando jorge ramon sergio alberto diego andres raul
ruben alvaro enrique ricardo eduardo jaime mario roberto guillermo hector gustavo arturo felipe emilio ignacio joaquin victor cesar carmen
josefa isabel dolores pilar ana francisca cristina marta lucia elena raquel rosa beatriz silvia rocio paula alba nuria sonia gabriela daniela
valentina camila mariana fernanda alejandra juana leticia susana yolanda joao paulo luiz marcos rodrigo thiago tiago gabriel mateus
matheus bruno leonardo vinicius caio renato marcelo fabio joaquim nuno goncalo duarte adriana aline bruna juliana larissa luciana marcia
marcela renata tatiana vanessa catarina mafalda esteban martinez gonzalo ximena

giuseppe giovanni luigi francesco angelo vincenzo pietro salvatore carlo franco domenico paolo michele giorgio aldo luciano alessandro marco
matteo lorenzo davide stefano luca riccardo giacomo enrico massimo claudio giulia francesca chiara federica alessia elisa paola giovanna caterina
giuseppina antonella cinzia donatella ilaria emanuele

andrzej piotr krzysztof stanislaw tomasz pawel jozef marcin marek michal grzegorz jerzy tadeusz lukasz zbigniew ryszard dariusz henryk mariusz
kazimierz wojciech mateusz rafal jakub jacek janusz katarzyna malgorzata agnieszka krystyna ewa elzbieta zofia magdalena joanna janina danuta
jadwiga aleksandra halina irena beata aneta dorota grazyna izabela justyna karolina natalia paulina sylwia jiri petr josef pavel tomas jaroslav
miroslav zdenek vaclav frantisek ondrej radek vojtech jana eva hana lenka katerina lucie alena zuzana ivana marketa tereza ivan dragan zoran
nikola milos marko aleksandar vladimir nenad dejan bojan petar tomislav jelena milica marija snezana ljiljana dragana jovana aleksandr aleksander
sergei sergey dmitry dmitri alexei alexey andrei andrey mikhail evgeny yevgeny igor oleg yuri yury nikolai nikolay viktor boris konstantin maxim maksim
ilya anatoly vitaly vasily gennady leonid ruslan artem kirill egor olga svetlana irina ekaterina anastasia galina ludmila lyudmila
yulia oksana nina tamara alina polina darya ksenia oleksandr serhiy andriy mykola volodymyr yuriy petro taras bohdan janis andris juris vytautas
istvan laszlo jozsef janos zoltan sandor gabor ferenc attila tamas balazs katalin erzsebet ilona agnes eszter zsuzsanna gheorghe vasile
mihai adrian cristian ionut razvan alexandru ioana mihaela andreea georgi dimitar giorgos georgios dimitris dimitrios nikos nikolaos kostas
konstantinos yannis ioannis panagiotis vasilis christos eleni aikaterini vasiliki angeliki

mehmet mustafa ahmet ali huseyin hasan ibrahim ismail osman yusuf murat omer ramazan halil suleyman abdullah mahmut emre burak serkan kemal orhan
fatma ayse emine hatice zeynep elif meryem zehra hanife merve busra ebru ozlem sevgi

mohammed mohamed muhammad mohammad ahmed ahmad mahmoud omar hassan hussein khaled khalid youssef yousef abdul tariq tarek karim kareem samir nabil
walid waleed rami hamza bilal amr amir tamer faisal majid rashid saeed salem salim jamal fatima aisha maryam mariam zainab khadija layla leila
noor salma amina yasmin yasmine huda rania dina nadia samira reem rana hossein mehdi mahdi farhad behrouz dariush shirin parisa zahra narges
azadeh avraham moshe yosef yitzhak shlomo yael tamar shira rivka

raj rajesh ramesh suresh mahesh ganesh sanjay vijay ajay anil sunil amit rahul rohit rohan ravi arjun arun ashok deepak dinesh gaurav harish manoj
mukesh naveen nikhil pankaj pradeep prakash praveen rakesh sachin sandeep sanjeev santosh shyam vikas vikram vinod vishal aditya akash ankit karthik
krishna siddharth varun priya pooja neha anjali sunita anita kavita geeta lakshmi radha rekha meena shreya sneha swati divya deepika nisha ritu shilpa
aishwarya ananya jyoti kiran manisha nandini padma pallavi preeti rani sarita savita sushma usha vandana vidya imran irfan asif farhan
kamran nadeem naveed saad salman shahid usman waqas zubair ayesha bushra farah iqra nazia rabia rubina saima shazia tahira uzma

wei ming jing hui lei xin ying hong jie tao hao peng feng jian kai liang mei qiang qing rong rui shan ting wen xia xiao yong yuan zhen
hiroshi takashi kenji akira yuki haruto sota takumi kenta daiki naoki satoshi makoto shinji kazuki ryota yusuke tetsuya hideki yoko keiko sachiko
tomoko naoko yumi akiko sakura hina yui aoi haruka misaki ayumi minjun jiho seojun jihoon hyun joon hye eun jae kyung seung
minh anh linh huong thu hoa hung duc phuong trang tuan thanh budi agus siti dewi putri rina joko somchai

kwame kofi kwabena akosua abena yaw chidi chinedu emeka ngozi chioma ifeoma oluwaseun tunde femi aminata mamadou moussa ousmane oumar abdoulaye
cheikh ibrahima mariama thabo sipho nomsa lerato themba zanele wanjiru kamau otieno achieng wambui juma neema tesfaye abebe tigist
"""

__all__ = ["FIRST_NAMES"]
